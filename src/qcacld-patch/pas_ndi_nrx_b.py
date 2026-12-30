#!/usr/bin/env python3
"""Native RX, step (b): no-peer path fix + timed RX filter (docs/inbound/native-rx.md). Runs after pas_ndi_nrx.py.

Not behind a switch (memory safety):
  * dp_rx_process_invalid_peer, passthru branch. It handed the frame to wonder and returned without clearing
    pdev->invalid_peer_head_msdu/tail; dp_rx_null_q_desc_handle_li clears them only if mpdu_done, so the next frame
    was chained to a buffer already given away: use-after-free, kernel panic of 2026-12-21. Now the list is
    detached first (first_nbuf too: no list is open any more), every buffer of it is handled, passthru_nrx_deliver is
    obeyed and the vdev is referenced while it is used.
  * dp_rx_err_handle_passthru_msdu_buf: vdev referenced too.
  * dp_rx_deliver_to_stack_no_peer, dp_rx_defrag_store_fragment: frames of the passthru vdev are freed (path "drop").

Params, all default 0:
  passthru_nrx_filter        0644 write N (1-300) = RX MAC filter on for N seconds, 0 = off now; read = seconds left.
                             Refused: ENODEV no session on a channel, ENOLINK no foreign peer mapped,
                             EBUSY the old passthru_rx_filter is in use.
  passthru_nrx_filter_state  ro
  passthru_nrx_decap         bool 0644 send rx_decap_type=RAW to the firmware at the next vdev create, before any peer
  passthru_nrx_auth          bool 0644 authorize the foreign peer (host + firmware) when the filter is switched on
The filter goes off by itself: timer, last foreign peer unmapped, channel change, stop, rejection, unload. All WMI
commands are sent from process context (param write or delayed work), never from softirq.
Logs, prefix S23NRX: filter on/off before it is sent, station commands from wonder, RX frames with their decap format.
Idempotent. Usage: pas_ndi_nrx_b.py <qcacld-3.0 dir>
"""
import sys

Q = sys.argv[1] if len(sys.argv) > 1 else "/work/b24n/qcacld-3.0"
D = Q + "/../qca-wifi-host-cmn/dp/wifi3.0/"
MARK = "S23_NRXB"

DP_TABLE = r'''/* S23_NRXB: foreign (not our own MAC) peers mapped on the passthru vdev, by peer id */
#define S23_NRX_PEERS 8
static struct { bool used; uint8_t vdev_id; uint16_t id; uint8_t mac[QDF_MAC_ADDR_SIZE]; } s23_nrx_peers[S23_NRX_PEERS];
static DEFINE_SPINLOCK(s23_nrx_peers_lock);
static atomic_t s23_nrx_data, s23_nrx_retry, s23_nrx_dup;
static u16 s23_nrx_last_seq = 0xffff;

unsigned int s23_nrx_foreign(uint8_t vdev_id, uint8_t *mac)
{
	unsigned int i, n = 0;
	unsigned long flags;

	spin_lock_irqsave(&s23_nrx_peers_lock, flags);
	for (i = 0; i < S23_NRX_PEERS; i++) {
		if (!s23_nrx_peers[i].used || s23_nrx_peers[i].vdev_id != vdev_id)
			continue;
		if (mac)
			memcpy(mac + n * QDF_MAC_ADDR_SIZE, s23_nrx_peers[i].mac, QDF_MAC_ADDR_SIZE);
		n++;
	}
	spin_unlock_irqrestore(&s23_nrx_peers_lock, flags);
	return n;
}

void s23_nrx_log_rearm(void)
{
	atomic_set(&s23_nrx_log, 40);
}

static void s23_nrx_peer_table(struct dp_vdev *vdev, const uint8_t *mac, uint16_t peer_id, bool map)
{
	int i, slot = -1;
	unsigned long flags;

	if (map && !memcmp(mac, vdev->mac_addr.raw, QDF_MAC_ADDR_SIZE))
		return;
	spin_lock_irqsave(&s23_nrx_peers_lock, flags);
	for (i = 0; i < S23_NRX_PEERS; i++) {
		if (s23_nrx_peers[i].used && s23_nrx_peers[i].id == peer_id) {
			s23_nrx_peers[i].used = false;
			slot = i;
		} else if (!s23_nrx_peers[i].used && slot < 0) {
			slot = i;
		}
	}
	if (map && slot >= 0) {
		s23_nrx_peers[slot].used = true;
		s23_nrx_peers[slot].vdev_id = vdev->vdev_id;
		s23_nrx_peers[slot].id = peer_id;
		memcpy(s23_nrx_peers[slot].mac, mac, QDF_MAC_ADDR_SIZE);
	}
	spin_unlock_irqrestore(&s23_nrx_peers_lock, flags);
	if (!map && !s23_nrx_foreign(vdev->vdev_id, NULL))
		s23_nrxf_peer_gone();
}

'''

NOPEER = r'''
/* S23_NRXB: frames of the passthru vdev without a peer. Consumes the whole list; mpdu may be the pdev's pending list,
 * so detach it before any buffer is freed or handed over. */
static void s23_nrx_nopeer(struct dp_soc *soc, struct dp_pdev *pdev, struct dp_vdev *vdev, qdf_nbuf_t mpdu)
{
	if (pdev->invalid_peer_head_msdu == mpdu) {
		pdev->invalid_peer_head_msdu = NULL;
		pdev->invalid_peer_tail_msdu = NULL;
		pdev->first_nbuf = false;
	}
	while (mpdu) {
		qdf_nbuf_t next = qdf_nbuf_next(mpdu);
		uint8_t *tlv = qdf_nbuf_data(mpdu);
		uint32_t pad = hal_rx_msdu_end_l3_hdr_padding_get(soc->hal_soc, tlv);

		if (skb_headlen(mpdu) < soc->rx_pkt_tlv_size + pad) {
			s23_nrx_count(S23_NRX_DROP);
			dp_rx_nbuf_free(mpdu);
		} else {
			dp_rx_skip_tlvs(soc, mpdu, pad);
			s23_nrx_rx(soc, vdev, NULL, mpdu, tlv, S23_NRX_NOPEER);
		}
		mpdu = next;
	}
}
'''

WMA = r'''
/* S23_NRXB: timed RX filter for the native RX tests (see src/qcacld-patch/pas_ndi_nrx_b.py) */
#define S23_NRXF_MAX 300
unsigned int s23_nrx_foreign(uint8_t vdev_id, uint8_t *mac);	/* dp_rx.c */
void s23_nrx_log_rearm(void);

static bool passthru_nrx_decap, passthru_nrx_auth;
module_param(passthru_nrx_decap, bool, 0644);
MODULE_PARM_DESC(passthru_nrx_decap, "PAS vdev on NDI fw: tell the firmware RX decap is RAW, at the next session start (0)");
module_param(passthru_nrx_auth, bool, 0644);
MODULE_PARM_DESC(passthru_nrx_auth, "PAS vdev on NDI fw: authorize the foreign peers when passthru_nrx_filter is switched on (0)");

enum { S23_OFF_NONE, S23_OFF_TIMER, S23_OFF_USER, S23_OFF_PEER, S23_OFF_CHANNEL, S23_OFF_STOP, S23_OFF_REJECTED, S23_OFF_UNLOAD };
static const char * const s23_nrxf_why[] = { "none", "timer", "user", "peer-gone", "channel", "stop", "rejected", "unload" };
static DEFINE_MUTEX(s23_nrxf_mtx);
static void s23_nrxf_work(struct work_struct *work);
static DECLARE_DELAYED_WORK(s23_nrxf_dw, s23_nrxf_work);
static bool s23_nrxf_on, s23_nrxf_active, s23_nrxf_wait;
static uint8_t s23_nrxf_id, s23_nrxf_mac[QDF_MAC_ADDR_SIZE];
static uint32_t s23_nrxf_freq;
static unsigned long s23_nrxf_deadline;
static atomic_t s23_nrxf_kick = ATOMIC_INIT(0);
static unsigned int s23_nrxf_ons, s23_nrxf_offs, s23_nrxf_last, s23_nrxf_tries, s23_nrxf_auths;
static int s23_nrxf_decap_sent = -1;

/* any context: ask the worker to switch the filter off now */
static void s23_nrxf_request_off(int why)
{
	if (!READ_ONCE(s23_nrxf_on))
		return;
	atomic_set(&s23_nrxf_kick, why);
	mod_delayed_work(system_wq, &s23_nrxf_dw, 0);
}

void s23_nrxf_peer_gone(void);
void s23_nrxf_peer_gone(void)
{
	s23_nrxf_request_off(S23_OFF_PEER);
}

/* s23_nrxf_mtx held */
static void s23_nrxf_off(int why)
{
	QDF_STATUS status;

	if (!s23_nrxf_on)
		return;
	pr_info("S23NRX: filter off (%s)\n", s23_nrxf_why[why]);
	status = s23_rxf_send(s23_nrxf_id, s23_nrxf_mac, s23_nrxf_freq, false);
	if (QDF_IS_STATUS_ERROR(status) && why != S23_OFF_STOP && why != S23_OFF_UNLOAD && s23_nrxf_tries++ < 5) {
		atomic_set(&s23_nrxf_kick, why);
		mod_delayed_work(system_wq, &s23_nrxf_dw, msecs_to_jiffies(200));
		return;
	}
	WRITE_ONCE(s23_nrxf_on, false);
	s23_nrxf_last = why;
	s23_nrxf_offs++;
}

static void s23_nrxf_work(struct work_struct *work)
{
	int why;

	mutex_lock(&s23_nrxf_mtx);
	if (s23_nrxf_on) {
		why = atomic_xchg(&s23_nrxf_kick, 0);
		if (!why && time_before(jiffies, s23_nrxf_deadline))
			mod_delayed_work(system_wq, &s23_nrxf_dw, s23_nrxf_deadline - jiffies);
		else
			s23_nrxf_off(why ? why : S23_OFF_TIMER);
	}
	mutex_unlock(&s23_nrxf_mtx);
}

/* the vdev is up on a channel / is about to leave it / is going away */
static void s23_nrxf_session(uint8_t id, uint32_t freq)
{
	mutex_lock(&s23_nrxf_mtx);
	s23_nrxf_off(S23_OFF_CHANNEL);
	s23_nrxf_id = id;
	s23_nrxf_freq = freq;
	s23_nrxf_active = true;
	mutex_unlock(&s23_nrxf_mtx);
}

void s23_nrxf_channel(void);
void s23_nrxf_channel(void)
{
	mutex_lock(&s23_nrxf_mtx);
	s23_nrxf_off(S23_OFF_CHANNEL);
	s23_nrxf_active = false;
	mutex_unlock(&s23_nrxf_mtx);
}

static void s23_nrxf_end(int why)
{
	mutex_lock(&s23_nrxf_mtx);
	s23_nrxf_off(why);
	s23_nrxf_active = false;
	mutex_unlock(&s23_nrxf_mtx);
	cancel_delayed_work_sync(&s23_nrxf_dw);
}

void s23_nrxf_unload(void);
void s23_nrxf_unload(void)
{
	s23_nrxf_end(S23_OFF_UNLOAD);
}

/* s23_nrxf_mtx held, session active */
static int s23_nrxf_switch_on(unsigned int secs)
{
	tp_wma_handle wma = cds_get_context(QDF_MODULE_ID_WMA);
	void *soc = cds_get_context(QDF_MODULE_ID_SOC);
	uint8_t macs[8 * QDF_MAC_ADDR_SIZE], *mac;
	struct wlan_objmgr_vdev *vdev;
	unsigned int i, n, ok = 0;
	unsigned long flags;
	QDF_STATUS status;

	if (!wma || !soc || cds_is_driver_recovering() || s23_nrxf_id >= wma->max_bssid)
		return -ENODEV;
	vdev = wma->interfaces[s23_nrxf_id].vdev;
	if (!vdev || wma->interfaces[s23_nrxf_id].type != WMI_VDEV_TYPE_NDI ||
	    wlan_vdev_mlme_get_opmode(vdev) != QDF_PASSTHRU_MODE)
		return -ENODEV;
	if (READ_ONCE(passthru_rx_filter) || s23_rxf_armed)
		return -EBUSY;

	/* "on" first, then look for peers: an unmap from here on finds it set and asks for the switch-off */
	qdf_mem_copy(s23_nrxf_mac, wlan_vdev_mlme_get_macaddr(vdev), QDF_MAC_ADDR_SIZE);
	s23_nrxf_deadline = jiffies + secs * HZ;
	s23_nrxf_tries = 0;
	atomic_set(&s23_nrxf_kick, 0);
	WRITE_ONCE(s23_nrxf_on, true);
	smp_mb();
	n = s23_nrx_foreign(s23_nrxf_id, macs);
	for (i = 0; i < n; i++) {
		mac = macs + i * QDF_MAC_ADDR_SIZE;
		if (!cdp_find_peer_exist_on_vdev(soc, s23_nrxf_id, mac))
			continue;
		ok++;
		if (!READ_ONCE(passthru_nrx_auth))
			continue;
		status = wma_set_peer_param(wma, mac, WMI_HOST_PEER_AUTHORIZE, 1, s23_nrxf_id);
		cdp_peer_state_update(soc, mac, OL_TXRX_PEER_STATE_AUTH);
		s23_nrxf_auths++;
		pr_info("S23NRX: authorize peer mac=%pM status=%d\n", mac, status);
	}
	if (!ok) {
		WRITE_ONCE(s23_nrxf_on, false);
		return -ENOLINK;
	}
	spin_lock_irqsave(&s23_rxf_lock, flags);
	s23_rxf_id = s23_nrxf_id;	/* the status event is matched against these */
	s23_rxf_freq = s23_nrxf_freq;
	s23_rxf_last_reply = -1;
	s23_nrxf_wait = !s23_rxf_expect;	/* with an older reply missing we can't tell which one is ours */
	spin_unlock_irqrestore(&s23_rxf_lock, flags);
	s23_nrx_log_rearm();
	pr_info("S23NRX: filter on for %u s, %u foreign peer(s), freq=%u\n", secs, ok, s23_nrxf_freq);
	status = s23_rxf_send(s23_nrxf_id, s23_nrxf_mac, s23_nrxf_freq, true);
	if (QDF_IS_STATUS_ERROR(status)) {
		s23_nrxf_wait = false;
		WRITE_ONCE(s23_nrxf_on, false);
		return -EIO;
	}
	s23_nrxf_ons++;
	/* an unmap may have asked for the switch-off meanwhile: do not postpone it */
	mod_delayed_work(system_wq, &s23_nrxf_dw, atomic_read(&s23_nrxf_kick) ? 0 : secs * HZ);
	return 0;
}

static int s23_nrxf_param_set(const char *val, const struct kernel_param *kp)
{
	unsigned int secs;
	int ret = kstrtouint(val, 0, &secs);

	if (ret)
		return ret;
	if (secs > S23_NRXF_MAX)
		return -EINVAL;
	mutex_lock(&s23_nrxf_mtx);
	if (!secs)
		s23_nrxf_off(S23_OFF_USER);
	else if (!s23_nrxf_active)
		ret = -ENODEV;
	else if (s23_nrxf_on)
		ret = -EALREADY;
	else
		ret = s23_nrxf_switch_on(secs);
	mutex_unlock(&s23_nrxf_mtx);
	if (ret)
		pr_info("S23NRX: filter on refused: %d\n", ret);
	return ret;
}

static int s23_nrxf_param_get(char *buf, const struct kernel_param *kp)
{
	unsigned long end = READ_ONCE(s23_nrxf_deadline);
	unsigned int left = 0;

	if (READ_ONCE(s23_nrxf_on))
		left = time_before(jiffies, end) ? DIV_ROUND_UP(end - jiffies, HZ) : 1;
	return scnprintf(buf, PAGE_SIZE, "%u\n", left);
}
static const struct kernel_param_ops s23_nrxf_ops = { .set = s23_nrxf_param_set, .get = s23_nrxf_param_get };
module_param_cb(passthru_nrx_filter, &s23_nrxf_ops, NULL, 0644);
MODULE_PARM_DESC(passthru_nrx_filter, "PAS vdev on NDI fw: write N (1-300): RX MAC filter on for N seconds; 0: off (default)");

static int s23_nrxf_state_get(char *buf, const struct kernel_param *kp)
{
	return scnprintf(buf, PAGE_SIZE, "on=%u session=%u foreign=%u ons=%u offs=%u last_off=%s auths=%u decap_sent=%d\n",
			 READ_ONCE(s23_nrxf_on), READ_ONCE(s23_nrxf_active), s23_nrx_foreign(READ_ONCE(s23_nrxf_id), NULL),
			 s23_nrxf_ons, s23_nrxf_offs, s23_nrxf_why[READ_ONCE(s23_nrxf_last)], s23_nrxf_auths, s23_nrxf_decap_sent);
}
static const struct kernel_param_ops s23_nrxf_state_ops = { .get = s23_nrxf_state_get };
module_param_cb(passthru_nrx_filter_state, &s23_nrxf_state_ops, NULL, 0444);

/* the vdev exists in the firmware and has no peer yet */
void s23_nrx_vdev_created(uint8_t id);
void s23_nrx_vdev_created(uint8_t id)
{
	tp_wma_handle wma = cds_get_context(QDF_MODULE_ID_WMA);
	QDF_STATUS status;

	s23_nrxf_decap_sent = -1;
	if (!READ_ONCE(passthru_nrx_decap) || !wma)
		return;
	pr_info("S23NRX: vdev=%u rx decap RAW -> firmware\n", id);
	status = wma_vdev_set_param(wma->wmi_handle, id, wmi_vdev_param_rx_decap_type, htt_cmn_pkt_type_raw);
	s23_nrxf_decap_sent = status;	/* 0 = sent */
	pr_info("S23NRX: vdev=%u rx decap status=%d\n", id, status);
}
'''


def sub(s, old, new, n=1):
    if s.count(old) != n:
        sys.exit("pas_ndi_nrx_b: anchor found %d times instead of %d: %r" % (s.count(old), n, old[:90]))
    return s.replace(old, new)


def dp_h(s):
    s = sub(s, "S23_NRX_NOPEER, S23_NRX_PATHS };", "S23_NRX_NOPEER, S23_NRX_DROP, S23_NRX_PATHS };")
    return sub(s, "void s23_nrx_count(enum s23_nrx_path path);\n",
               "void s23_nrx_count(enum s23_nrx_path path);\n/* " + MARK + " */\n"
               "unsigned int s23_nrx_foreign(uint8_t vdev_id, uint8_t *mac);\nvoid s23_nrx_log_rearm(void);\nvoid s23_nrxf_peer_gone(void);\n")


def dp_rx(s):
    a = "static int s23_nrx_stats_get(char *buf, const struct kernel_param *kp)\n"
    s = sub(s, a, DP_TABLE + a)
    s = sub(s, "sg=%u dropped=%u delivered=%u err=%u last=%*phN\\n\",",
            "sg=%u dropped=%u delivered=%u err=%u drop=%u data=%u retry=%u dup=%u last=%*phN\\n\",")
    s = sub(s, "\t\t\t atomic_read(&s23_nrx_err), (int)sizeof(s23_nrx_hdr), s23_nrx_hdr);",
            "\t\t\t atomic_read(&s23_nrx_err), atomic_read(&s23_nrx_in[S23_NRX_DROP]), atomic_read(&s23_nrx_data),\n"
            "\t\t\t atomic_read(&s23_nrx_retry), atomic_read(&s23_nrx_dup), (int)sizeof(s23_nrx_hdr), s23_nrx_hdr);")
    s = sub(s, "\tpr_info(\"S23NRX: peer %s id=%u mac=%pM vdev=%u\\n\", map ? \"map\" : \"unmap\", peer_id, mac, vdev->vdev_id);\n",
            "\tpr_info(\"S23NRX: peer %s id=%u mac=%pM vdev=%u\\n\", map ? \"map\" : \"unmap\", peer_id, mac, vdev->vdev_id);\n"
            "\ts23_nrx_peer_table(vdev, mac, peer_id, map);\n")
    s = sub(s, "\tbool deliver = READ_ONCE(passthru_nrx_deliver);\n",
            "\tbool deliver = READ_ONCE(passthru_nrx_deliver);\n"
            "\t/* what the hardware really did: 0 raw 802.11, 1 native wifi, 2 ethernet II, 3 802.3 */\n"
            "\tuint32_t fmt = hal_rx_tlv_decap_format_get(soc->hal_soc, rx_tlv_hdr);\n")
    s = sub(s, "\t\tmemcpy(s23_nrx_hdr, nbuf->data, sizeof(s23_nrx_hdr));\n",
            "\t\tmemcpy(s23_nrx_hdr, nbuf->data, sizeof(s23_nrx_hdr));\n"
            "\tif (fmt == HAL_HW_RX_DECAP_FORMAT_RAW && skb_headlen(nbuf) >= 24 && (nbuf->data[0] & 0x0f) == 0x08) {\n"
            "\t\tu16 seq = nbuf->data[22] | nbuf->data[23] << 8;\n\n"
            "\t\tatomic_inc(&s23_nrx_data);\n"
            "\t\tif (nbuf->data[1] & 0x08) {\n"
            "\t\t\tatomic_inc(&s23_nrx_retry);\n"
            "\t\t\tif (seq == s23_nrx_last_seq)\n\t\t\t\tatomic_inc(&s23_nrx_dup);\n"
            "\t\t}\n\t\ts23_nrx_last_seq = seq;\n\t}\n")
    s = sub(s, "S23NRX: rx path=%u peer=%d len=%u sg=%u deliver=%u hdr=%*phN\\n\", path,",
            "S23NRX: rx path=%u peer=%d fmt=%u len=%u sg=%u deliver=%u hdr=%*phN\\n\", path,")
    s = sub(s, "\t\t\ttxrx_peer ? txrx_peer->peer_id : -1, qdf_nbuf_len(nbuf),", "\t\t\ttxrx_peer ? txrx_peer->peer_id : -1, fmt, qdf_nbuf_len(nbuf),")
    s = sub(s, "\tif (!vdev->osif_rx || dp_rx_deliver_raw_passthru(", "\tif (fmt != HAL_HW_RX_DECAP_FORMAT_RAW || !vdev->osif_rx || dp_rx_deliver_raw_passthru(")
    a = "\tatomic_inc(&s23_nrx_delivered);\n}\n"
    s = sub(s, a, a + NOPEER)
    a = '''			uint32_t l3_hdr_pad;

			qdf_spin_unlock_bh(&pdev->vdev_list_lock);

			l3_hdr_pad =
				hal_rx_msdu_end_l3_hdr_padding_get(soc->hal_soc,
								   rx_tlv_hdr);

			dp_rx_skip_tlvs(soc, mpdu, l3_hdr_pad);
			s23_nrx_count(S23_NRX_NOPEER);
			if (dp_rx_deliver_raw_passthru(soc, vdev, NULL, mpdu,
						       rx_tlv_hdr))
				goto free;
			else
				return 0;
'''
    s = sub(s, a, '''			/* S23_NRXB */
			if (dp_vdev_get_ref(soc, vdev, DP_MOD_ID_RX_ERR) !=
			    QDF_STATUS_SUCCESS) {
				qdf_spin_unlock_bh(&pdev->vdev_list_lock);
				goto free;
			}
			qdf_spin_unlock_bh(&pdev->vdev_list_lock);
			s23_nrx_nopeer(soc, pdev, vdev, mpdu);
			dp_vdev_unref_delete(soc, vdev, DP_MOD_ID_RX_ERR);
			return 0;
''')
    a = "\tif (!vdev || vdev->delete.pending)\n\t\tgoto deliver_fail;\n\n\tif (qdf_unlikely(qdf_nbuf_is_frag(nbuf)))\n\t\tgoto deliver_fail;\n"
    return sub(s, a, a + "\n\tif (qdf_unlikely(vdev->opmode == wlan_op_mode_passthru)) { /* " + MARK + " */\n"
               "\t\ts23_nrx_count(S23_NRX_DROP);\n\t\tgoto deliver_fail;\n\t}\n")


def dp_err(s):
    s = sub(s, "\t\t\tqdf_spin_unlock_bh(&pdev->vdev_list_lock);\n\n\t\t\tdp_rx_skip_tlvs(soc, nbuf, l3_hdr_pad);\n",
            "\t\t\tif (dp_vdev_get_ref(soc, vdev, DP_MOD_ID_RX_ERR) != /* " + MARK + " */\n\t\t\t    QDF_STATUS_SUCCESS)\n\t\t\t\tbreak;\n"
            "\t\t\tqdf_spin_unlock_bh(&pdev->vdev_list_lock);\n\n\t\t\tdp_rx_skip_tlvs(soc, nbuf, l3_hdr_pad);\n")
    a = "\t\t\ts23_nrx_rx(soc, vdev, NULL, nbuf, rx_tlv_hdr, S23_NRX_REO); /* S23_NRX */\n"
    return sub(s, a, a + "\t\t\tdp_vdev_unref_delete(soc, vdev, DP_MOD_ID_RX_ERR);\n")


def defrag(s):
    a = "\tif (tid >= DP_MAX_TIDS) {\n\t\tdp_info(\"TID out of bounds: %d\", tid);\n"
    return sub(s, a, "\tif (qdf_unlikely(txrx_peer->vdev->opmode == wlan_op_mode_passthru)) { /* " + MARK + " */\n"
               "\t\ts23_nrx_count(S23_NRX_DROP);\n\t\tgoto discard_frag;\n\t}\n\n" + a)


def wma_data(s):
    s = sub(s, "static void s23_rxf_send(uint8_t id,", "static QDF_STATUS s23_rxf_send(uint8_t id,")
    i = s.index("static QDF_STATUS s23_rxf_send(")
    j = s.index("void s23_pas_rx_filter_set(uint8_t id, uint32_t freq);", i)
    f = sub(s[i:j], "\tif (!wma)\n\t\treturn;\n", "\tif (!wma)\n\t\treturn QDF_STATUS_E_FAILURE;\n")
    f = sub(f, "\tspin_unlock_irqrestore(&s23_rxf_lock, flags);\n}\n", "\tspin_unlock_irqrestore(&s23_rxf_lock, flags);\n\treturn status;\n}\n")
    s = s[:i] + f + WMA + "\n" + s[j:]
    s = sub(s, "\tif (!READ_ONCE(passthru_rx_filter) || !wma || id >= wma->max_bssid || !freq)\n\t\treturn;\n",
            "\tif (freq)\n\t\ts23_nrxf_session(id, freq); /* " + MARK + " */\n"
            "\tif (!READ_ONCE(passthru_rx_filter) || !wma || id >= wma->max_bssid || !freq)\n\t\treturn;\n")
    s = sub(s, "\tbool armed;\n\n\tspin_lock_irqsave(&s23_rxf_lock, flags);\n\tarmed = s23_rxf_armed;\n",
            "\tbool armed;\n\n\ts23_nrxf_end(S23_OFF_STOP); /* " + MARK + " */\n\tspin_lock_irqsave(&s23_rxf_lock, flags);\n\tarmed = s23_rxf_armed;\n")
    s = sub(s, "\tunsigned long flags;\n\tbool owned;\n", "\tunsigned long flags;\n\tbool owned, rejected = false;\n")
    s = sub(s, "\t\ts23_rxf_last_reply = status;\n\t}\n",
            "\t\ts23_rxf_last_reply = status;\n\t\trejected = s23_nrxf_wait && !status;\n\t\ts23_nrxf_wait = false;\n\t}\n")
    return sub(s, "(1=success, 0=rejected)\\n\", id, status);\n\treturn owned;\n",
               "(1=success, 0=rejected)\\n\", id, status);\n\tif (rejected)\n\t\ts23_nrxf_request_off(S23_OFF_REJECTED);\n\treturn owned;\n")


def wma_dev(s):
    s = sub(s, "\tif (s23_pas_ndi(vdev, vdev_mlme->mgmt.generic.type) ||\n\t    mlme_vdev_uses_self_peer(vdev_mlme->mgmt.generic.type,\n"
            "\t\t\t\t     vdev_mlme->mgmt.generic.subtype)) {\n",
            "\tif (s23_pas_ndi(vdev, vdev_mlme->mgmt.generic.type)) /* " + MARK + " */\n\t\ts23_nrx_vdev_created(wlan_vdev_get_id(vdev));\n"
            "\tif (s23_pas_ndi(vdev, vdev_mlme->mgmt.generic.type) ||\n\t    mlme_vdev_uses_self_peer(vdev_mlme->mgmt.generic.type,\n"
            "\t\t\t\t     vdev_mlme->mgmt.generic.subtype)) {\n")
    return sub(s, "static inline bool s23_pas_ndi(struct wlan_objmgr_vdev *vdev, uint32_t type)\n",
               "void s23_nrx_vdev_created(uint8_t id); /* " + MARK + ", wma_data.c */\n"
               "static inline bool s23_pas_ndi(struct wlan_objmgr_vdev *vdev, uint32_t type)\n")


def wondertap(s):
    s = sub(s, "void s23_pas_rx_filter_clear(void);\n", "void s23_pas_rx_filter_clear(void);\nvoid s23_nrxf_channel(void); /* " + MARK + " */\n")
    a = "\tcdp_config_param_type val;\n\tQDF_STATUS status;\n\tint ret;\n\n"
    i = s.index("__wlan_hdd_set_wondertap_channel(struct hdd_context")
    j = s.index("\n}\n", i)
    s = s[:i] + sub(s[i:j], a, a + "\ts23_nrxf_channel(); /* " + MARK + ": filter off before leaving the channel */\n\n") + s[j:]
    i = s.index("\nwlan_hdd_wondertap_set_station_info(void *handle,")
    j = s.index("\n}\n", i)
    a = "\thdd_ctx    = g_wt_ctx->hdd_ctx;\n"
    return s[:i] + sub(s[i:j], a, "\t/* " + MARK + ": the only place where a foreign peer is asked for */\n"
                       "\tpr_info(\"S23NRX: station action=%d mac=%pM aid=%u caps=0x%x\\n\", action, info->mac, info->aid, info->capability_mask);\n" + a) + s[j:]


def hdd_main(s):
    a = "\thdd_place_marker(NULL, \"START UNLOADING\", NULL);\n"
    s = sub(s, a, a + "\ts23_nrxf_unload(); /* " + MARK + " */\n")
    return sub(s, "void hdd_driver_unload(void)\n{", "void s23_nrxf_unload(void);\nvoid hdd_driver_unload(void)\n{")


# all anchors are checked before the first file is written
todo = []
for name, fn in ((D + "dp_rx.h", dp_h), (D + "dp_rx.c", dp_rx), (D + "dp_rx_err.c", dp_err), (D + "dp_rx_defrag.c", defrag),
                 (Q + "/core/wma/src/wma_data.c", wma_data), (Q + "/core/wma/src/wma_dev_if.c", wma_dev),
                 (Q + "/core/hdd/src/wlan_hdd_wondertap.c", wondertap), (Q + "/core/hdd/src/wlan_hdd_main.c", hdd_main)):
    s = open(name).read()
    if MARK in s:
        print("pas_ndi_nrx_b: %s already patched" % name.rsplit("/", 1)[-1])
    else:
        todo.append((name, fn(s)))
for name, s in todo:
    open(name, "w").write(s)
    print("pas_ndi_nrx_b: patched", name.rsplit("/", 1)[-1])
