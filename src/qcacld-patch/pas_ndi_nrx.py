#!/usr/bin/env python3
"""Native RX for the PAS/NDI wondertap vdev, step 0: diagnostics + safe receive paths (docs/inbound/native-rx.md).

Problem: the wondertap vdev has RAW decap but no osif_rsim_rx_decap callback, and the LI datapath (qca6490) lacks the
passthru branch of the BE one, so the first data frame matched to a peer of that vdev would call a NULL pointer in
dp_rx_deliver_to_stack(). Now every path that can hold such a frame goes through s23_nrx_rx(), one frame at a time:

  path  where                                                         before
  main  dp_rx_process_li (li/dp_li_rx.c)                              NULL call
  nullq dp_rx_null_q_desc_handle_li, after the REO queue is set up    dropped (peer not authorized)
  raw   dp_rx_deliver_raw, passthru branch (dp_rx.c)                  delivered, buffer leaked on error
  reo   dp_rx_err_handle_passthru_msdu_buf (dp_rx_err.c)              delivered, buffer leaked on error
  stack dp_rx_deliver_to_stack (defragmented and other frames)        NULL call; now counted and freed (no RX TLVs)
  nopeer dp_rx_process_invalid_peer: unchanged, only counted

Params: passthru_nrx_deliver (bool, default 0, 0644)  0 = count and free, 1 = add radiotap and hand to wonder
        passthru_nrx_stats   (ro)                     one line of counters, saved each second by inbound-watch.sh
Log prefix S23NRX: (peer map/unmap, first 40 frames after each peer map).
Idempotent. Usage: pas_ndi_nrx.py <qcacld-3.0 dir>
"""
import sys

Q = sys.argv[1] if len(sys.argv) > 1 else "/work/b24n/qcacld-3.0"
D = Q + "/../qca-wifi-host-cmn/dp/wifi3.0/"
MARK = "S23_NRX"

H = r'''/* S23_NRX: see src/qcacld-patch/pas_ndi_nrx.py */
enum s23_nrx_path { S23_NRX_MAIN, S23_NRX_NULLQ, S23_NRX_RAW, S23_NRX_REO, S23_NRX_STACK, S23_NRX_NOPEER, S23_NRX_PATHS };
void s23_nrx_count(enum s23_nrx_path path);
void s23_nrx_rx(struct dp_soc *soc, struct dp_vdev *vdev, struct dp_txrx_peer *txrx_peer, qdf_nbuf_t nbuf,
		uint8_t *rx_tlv_hdr, enum s23_nrx_path path);
void s23_nrx_peer_event(struct dp_vdev *vdev, const uint8_t *mac, uint16_t peer_id, bool map);

'''

C = r'''
/* S23_NRX: see src/qcacld-patch/pas_ndi_nrx.py */
#include <linux/moduleparam.h>
static bool passthru_nrx_deliver;
module_param(passthru_nrx_deliver, bool, 0644);
MODULE_PARM_DESC(passthru_nrx_deliver, "PAS vdev: frames received through a peer: 0 = count and free (default), 1 = deliver to wonder");

static atomic_t s23_nrx_in[S23_NRX_PATHS], s23_nrx_map, s23_nrx_unmap, s23_nrx_dropped, s23_nrx_delivered, s23_nrx_err;
static atomic_t s23_nrx_sg, s23_nrx_log;
static u8 s23_nrx_hdr[24];

static int s23_nrx_stats_get(char *buf, const struct kernel_param *kp)
{
	return scnprintf(buf, PAGE_SIZE,
			 "map=%u unmap=%u main=%u nullq=%u raw=%u reo=%u stack=%u nopeer=%u sg=%u dropped=%u delivered=%u err=%u last=%*phN\n",
			 atomic_read(&s23_nrx_map), atomic_read(&s23_nrx_unmap),
			 atomic_read(&s23_nrx_in[S23_NRX_MAIN]), atomic_read(&s23_nrx_in[S23_NRX_NULLQ]),
			 atomic_read(&s23_nrx_in[S23_NRX_RAW]), atomic_read(&s23_nrx_in[S23_NRX_REO]),
			 atomic_read(&s23_nrx_in[S23_NRX_STACK]), atomic_read(&s23_nrx_in[S23_NRX_NOPEER]),
			 atomic_read(&s23_nrx_sg), atomic_read(&s23_nrx_dropped), atomic_read(&s23_nrx_delivered),
			 atomic_read(&s23_nrx_err), (int)sizeof(s23_nrx_hdr), s23_nrx_hdr);
}
static const struct kernel_param_ops s23_nrx_stats_ops = { .get = s23_nrx_stats_get };
module_param_cb(passthru_nrx_stats, &s23_nrx_stats_ops, NULL, 0444);

void s23_nrx_count(enum s23_nrx_path path)
{
	atomic_inc(&s23_nrx_in[path]);
}

void s23_nrx_peer_event(struct dp_vdev *vdev, const uint8_t *mac, uint16_t peer_id, bool map)
{
	if (vdev->opmode != wlan_op_mode_passthru)
		return;
	atomic_inc(map ? &s23_nrx_map : &s23_nrx_unmap);
	if (map)
		atomic_set(&s23_nrx_log, 40);
	pr_info("S23NRX: peer %s id=%u mac=%pM vdev=%u\n", map ? "map" : "unmap", peer_id, mac, vdev->vdev_id);
}

/* Takes one frame (RX TLVs already pulled, rx_tlv_hdr still points at them) and always consumes it. */
void s23_nrx_rx(struct dp_soc *soc, struct dp_vdev *vdev, struct dp_txrx_peer *txrx_peer, qdf_nbuf_t nbuf,
		uint8_t *rx_tlv_hdr, enum s23_nrx_path path)
{
	bool deliver = READ_ONCE(passthru_nrx_deliver);

	s23_nrx_count(path);
	qdf_nbuf_set_next(nbuf, NULL);
	if (skb_has_frag_list(nbuf))
		atomic_inc(&s23_nrx_sg);
	if (skb_headlen(nbuf) >= sizeof(s23_nrx_hdr))
		memcpy(s23_nrx_hdr, nbuf->data, sizeof(s23_nrx_hdr));
	if (atomic_add_unless(&s23_nrx_log, -1, 0))
		pr_info("S23NRX: rx path=%u peer=%d len=%u sg=%u deliver=%u hdr=%*phN\n", path,
			txrx_peer ? txrx_peer->peer_id : -1, qdf_nbuf_len(nbuf), skb_has_frag_list(nbuf), deliver,
			(int)min_t(unsigned int, skb_headlen(nbuf), 48), nbuf->data);
	if (!deliver) {
		atomic_inc(&s23_nrx_dropped);
		dp_rx_nbuf_free(nbuf);
		return;
	}
	if (!vdev->osif_rx || dp_rx_deliver_raw_passthru(soc, vdev, txrx_peer, nbuf, rx_tlv_hdr)) {
		atomic_inc(&s23_nrx_err);
		dp_rx_nbuf_free(nbuf);
		return;
	}
	atomic_inc(&s23_nrx_delivered);
}
'''


def sub(s, old, new):
    if s.count(old) != 1:
        sys.exit("pas_ndi_nrx: anchor found %d times: %r" % (s.count(old), old[:90]))
    return s.replace(old, new)


def header(s):
    return sub(s, "/**\n * dp_rx_is_passthru_msdu_buf() - check whether",
               H + "/**\n * dp_rx_is_passthru_msdu_buf() - check whether")


def rx(s):
    s = sub(s, "\t\t\tdp_rx_deliver_raw_passthru(vdev->pdev->soc, vdev,\n\t\t\t\t\t\t   txrx_peer, nbuf,\n\t\t\t\t\t\t   rx_pkt_tlvs);\n",
            "\t\t\ts23_nrx_rx(vdev->pdev->soc, vdev, txrx_peer, nbuf, rx_pkt_tlvs, S23_NRX_RAW);\n")
    s = sub(s, "\t\t\tif (dp_rx_deliver_raw_passthru(soc, vdev, NULL, mpdu,",
            "\t\t\ts23_nrx_count(S23_NRX_NOPEER);\n\t\t\tif (dp_rx_deliver_raw_passthru(soc, vdev, NULL, mpdu,")
    # the helpers go right after dp_rx_deliver_raw_passthru(), inside its #ifdef DRIVER_PASSTHRU_MODE
    a = "\t\tvdev->osif_rx(vdev->osif_vdev, nbuf);\n\n\treturn 0;\n}\n"
    s = sub(s, a, a + C)
    a = ("\t\t\t\t  qdf_nbuf_t nbuf_tail)\n{\n"
         "\tif (dp_rx_validate_rx_callbacks(soc, vdev, txrx_peer, nbuf_head) !=\n"
         "\t\t\t\t\tQDF_STATUS_SUCCESS)\n\t\treturn QDF_STATUS_E_FAILURE;\n\n"
         "\tif (qdf_unlikely(vdev->rx_decap_type == htt_cmn_pkt_type_raw) ||")
    b = a.replace("{\n\tif (dp_rx_validate", "{\n"
                  "\t/* " + MARK + ": no RX TLVs here and no rsim_rx_decap callback on this vdev */\n"
                  "\tif (qdf_unlikely(vdev && vdev->opmode == wlan_op_mode_passthru)) {\n"
                  "\t\twhile (nbuf_head) {\n"
                  "\t\t\tqdf_nbuf_t next = qdf_nbuf_next(nbuf_head);\n\n"
                  "\t\t\ts23_nrx_count(S23_NRX_STACK);\n"
                  "\t\t\tdp_rx_nbuf_free(nbuf_head);\n"
                  "\t\t\tnbuf_head = next;\n"
                  "\t\t}\n"
                  "\t\treturn QDF_STATUS_SUCCESS;\n"
                  "\t}\n\n\tif (dp_rx_validate")
    return sub(s, a, b)


def li(s):
    a = "\t\tdp_rx_send_pktlog(soc, rx_pdev, nbuf, QDF_TX_RX_STATUS_OK);\n"
    s = sub(s, a, "\t\t/* " + MARK + ": the passthru branch the BE path has */\n"
            "\t\tif (qdf_unlikely(vdev->opmode == wlan_op_mode_passthru)) {\n"
            "\t\t\ts23_nrx_rx(soc, vdev, txrx_peer, nbuf, rx_tlv_hdr, S23_NRX_MAIN);\n"
            "\t\t\tnbuf = next;\n\t\t\tcontinue;\n\t\t}\n\n" + a)
    a = "\teh = (qdf_ether_header_t *)qdf_nbuf_data(nbuf);\n\n\tif (!txrx_peer->authorize) {\n"
    return sub(s, a, "\tif (qdf_unlikely(vdev->opmode == wlan_op_mode_passthru)) { /* " + MARK + " */\n"
               "\t\ts23_nrx_rx(soc, vdev, txrx_peer, nbuf, rx_tlv_hdr, S23_NRX_NULLQ);\n"
               "\t\treturn QDF_STATUS_SUCCESS;\n\t}\n\n" + a)


def err(s):
    return sub(s, "\t\t\tdp_rx_deliver_raw_passthru(soc, vdev, NULL, nbuf,\n\t\t\t\t\t\t   rx_tlv_hdr);\n",
               "\t\t\ts23_nrx_rx(soc, vdev, NULL, nbuf, rx_tlv_hdr, S23_NRX_REO); /* " + MARK + " */\n")


def peer(s):
    s = sub(s, "\t\t\tvdev = peer->vdev;\n\t\t\t/* Only check for STA Vdev and peer is not for TDLS */\n",
            "\t\t\tvdev = peer->vdev;\n\t\t\ts23_nrx_peer_event(vdev, peer_mac_addr, peer_id, true); /* " + MARK + " */\n"
            "\t\t\t/* Only check for STA Vdev and peer is not for TDLS */\n")
    return sub(s, "\tvdev = peer->vdev;\n\n\tif (peer->txrx_peer) {\n\t\tstruct cdp_txrx_peer_params_update params = {0};\n",
               "\tvdev = peer->vdev;\n\tif (!is_wds)\n\t\ts23_nrx_peer_event(vdev, peer->mac_addr.raw, peer_id, false); /* " + MARK + " */\n\n"
               "\tif (peer->txrx_peer) {\n\t\tstruct cdp_txrx_peer_params_update params = {0};\n")


# all anchors are checked before the first file is written
todo = []
for name, fn in (("dp_rx.h", header), ("dp_rx.c", rx), ("li/dp_li_rx.c", li), ("dp_rx_err.c", err), ("dp_peer.c", peer)):
    s = open(D + name).read()
    if MARK in s:
        print("pas_ndi_nrx: %s already patched" % name)
    else:
        todo.append((name, fn(s)))
for name, s in todo:
    open(D + name, "w").write(s)
    print("pas_ndi_nrx: patched", name)
