#!/usr/bin/env python3
"""Run the driver's real no-peer receive code on the build machine under AddressSanitizer (reproduces the panic of
2026-12-21). Extracts dp_rx_chain_msdus_li, dp_rx_process_invalid_peer (MCL variant) and the s23_nrx helpers from the
patched sources and links them with small stand-ins for the kernel parts.
  nopeer-hosttest.py <dir with dp_rx.c> <dir with dp_li_rx.c>     exit 0 = every scenario clean
"""
import os, re, subprocess, sys, tempfile

rx = open(sys.argv[1] + "/dp_rx.c").read()
li = open(sys.argv[2] + "/dp_li_rx.c").read()


def func(s, start, last=False):
    i = s.rindex(start) if last else s.index(start)
    return s[i:s.index("\n}\n", i) + 3]


new = "static void s23_nrx_nopeer(" in rx
parts = [func(rx, "void s23_nrx_rx(struct dp_soc *soc")]
if new:
    parts.append(func(rx, "static void s23_nrx_nopeer("))
parts.append(func(rx, "uint8_t dp_rx_process_invalid_peer(", last=True))
parts.append(func(li, "bool dp_rx_chain_msdus_li("))

C = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
typedef uint16_t u16; typedef uint32_t atomic_t;
typedef struct sk_buff { struct sk_buff *next; uint8_t *data; unsigned int len, n; bool st, en; uint8_t buf[512]; } *qdf_nbuf_t;
struct tlv { uint32_t ppdu, attn_ppdu, done, fmt, pad; };          /* stands for the 384 bytes of RX TLVs */
enum { TLV = 64 };
typedef enum { QDF_STATUS_SUCCESS, QDF_STATUS_E_INVAL } QDF_STATUS;
struct ieee80211_frame { uint8_t i_fc[2], i_dur[2], i_addr1[6], i_addr2[6], i_addr3[6], i_seq[2]; };
struct mac { uint8_t raw[6]; };
struct dp_soc; struct dp_txrx_peer { int peer_id; };
struct dp_vdev { int opmode, vdev_id, ref; struct mac mac_addr; int (*osif_rx)(void *, qdf_nbuf_t); void *osif_vdev; struct dp_vdev *nx; };
struct dp_pdev { struct dp_soc *soc; qdf_nbuf_t invalid_peer_head_msdu, invalid_peer_tail_msdu; bool first_nbuf; uint32_t ppdu_id; int vdev_list_lock; struct dp_vdev *first; };
struct ol { void (*rx_invalid_peer)(uint8_t, void *); };
struct dp_soc { void *hal_soc; uint32_t rx_pkt_tlv_size; struct { struct ol *ol_ops; } cdp_soc; struct dp_pdev *p; };
struct dp_peer { int x; };
enum { wlan_op_mode_ap = 1, wlan_op_mode_passthru = 9, DP_MOD_ID_RX_ERR = 1, QDF_MAC_ADDR_SIZE = 6, DP_MAX_INVALID_BUFFERS = 10 };
enum { HAL_HW_RX_DECAP_FORMAT_RAW };
enum s23_nrx_path { S23_NRX_MAIN, S23_NRX_NULLQ, S23_NRX_RAW, S23_NRX_REO, S23_NRX_STACK, S23_NRX_NOPEER, S23_NRX_DROP, S23_NRX_PATHS };
static bool passthru_nrx_deliver; static uint32_t in[S23_NRX_PATHS], s23_nrx_sg, s23_nrx_log, s23_nrx_dropped, s23_nrx_delivered, s23_nrx_err, s23_nrx_data, s23_nrx_retry, s23_nrx_dup;
static u16 s23_nrx_last_seq; static uint8_t s23_nrx_hdr[24]; static int live, warns, wonder;
#define T(x) ((struct tlv *)(x))
#define READ_ONCE(x) (x)
#define qdf_unlikely(x) (x)
#define atomic_inc(p) (++*(p))
#define atomic_add_unless(p, a, u) (*(p) != (u) ? (*(p) += (a), 1) : 0)
#define pr_info(...) ((void)0)
#define skb_has_frag_list(s) 0
#define skb_headlen(s) ((s)->len)
#define min_t(t, a, b) ((a) < (b) ? (a) : (b))
#define qdf_nbuf_next(n) ((n)->next)
#define qdf_nbuf_set_next(n, v) ((n)->next = (v))
#define qdf_nbuf_data(n) ((n)->data)
#define qdf_nbuf_len(n) ((n)->len)
#define qdf_nbuf_set_rx_chfrag_start(n, v) ((n)->st = v)
#define qdf_nbuf_set_rx_chfrag_end(n, v) ((n)->en = v)
#define QDF_NBUF_CB_RX_NUM_ELEMENTS_IN_LIST(h) ((h)->n)
#define qdf_mem_cmp memcmp
#define qdf_spin_lock_bh(l) (++*(l))
#define qdf_spin_unlock_bh(l) (--*(l))
#define DP_PDEV_ITERATE_VDEV_LIST(p, v) for (v = (p)->first; v; v = v->nx)
#define dp_get_pdev_for_lmac_id(s, m) ((s)->p)
#define hal_rx_pkt_hdr_get(h, t) ((t) + TLV)
#define hal_rx_msdu_end_l3_hdr_padding_get(h, t) (T(t)->pad)
#define hal_rx_tlv_decap_format_get(h, t) (T(t)->fmt)
#define hal_rx_get_ppdu_id(h, t) (T(t)->ppdu)
#define hal_rx_attn_phy_ppdu_id_get(h, t) (T(t)->attn_ppdu)
#define hal_rx_attn_msdu_done_get(h, t) (T(t)->done)
#define dp_monitor_get_mpdu_status(...) ((void)0)
#define qdf_assert_always(c) do { if (!(c)) warns++; } while (0)
#define DP_PDEV_INVALID_PEER_MSDU_CHECK(h, t) do { qdf_assert_always(!(h)); qdf_assert_always(!(t)); } while (0)
#define DP_RX_LIST_APPEND(head, tail, elem) do { if (!(head)) { (head) = (elem); (head)->n = 1; } else { (tail)->next = (elem); (head)->n++; } (tail) = (elem); (tail)->next = NULL; } while (0)
#define dp_rx_info_rl(...) ((void)0)
#define dp_rx_debug(...) ((void)0)
#define dp_info(...) ((void)0)
#define dp_err_rl(...) ((void)0)
#define QDF_TRACE_ERROR_RL(...) ((void)0)
#define DP_STATS_INC(...) ((void)0)
#define QDF_MAC_ADDR_REF(a) (a)
#define qdf_is_macaddr_group(a) 0
#define DP_FRAME_IS_DATA(w) 1
#define dp_peer_find_hash_find(...) NULL
#define dp_peer_unref_delete(...) ((void)0)
#define dp_rx_skip_tlvs(s, n, p) ((n)->data += (s)->rx_pkt_tlv_size + (p), (n)->len -= (s)->rx_pkt_tlv_size + (p))
static QDF_STATUS dp_vdev_get_ref(struct dp_soc *s, struct dp_vdev *v, int m) { (void)s; (void)m; if (!v->ref) return QDF_STATUS_E_INVAL; v->ref++; return QDF_STATUS_SUCCESS; }
static void dp_vdev_unref_delete(struct dp_soc *s, struct dp_vdev *v, int m) { (void)s; (void)m; v->ref--; }
static void dp_rx_nbuf_free(qdf_nbuf_t n) { live--; free(n); }
static void s23_nrx_count(enum s23_nrx_path p) { in[p]++; }
/* like dp_rx_deliver_raw_passthru: on success the buffer belongs to wonder, which frees it soon */
static int dp_rx_deliver_raw_passthru(struct dp_soc *s, struct dp_vdev *v, struct dp_txrx_peer *p, qdf_nbuf_t n, uint8_t *t)
{ (void)s; (void)p; (void)t; return v->osif_rx(v->osif_vdev, n); }
static int to_wonder(void *x, qdf_nbuf_t n) { (void)x; wonder++; dp_rx_nbuf_free(n); return 0; }
''' + "\n".join(parts) + r'''
static struct dp_vdev pas = { .opmode = wlan_op_mode_passthru, .vdev_id = 1, .ref = 1, .osif_rx = to_wonder };
static struct ol ops; static struct dp_pdev pd = { .first = &pas }; static struct dp_soc soc = { .rx_pkt_tlv_size = TLV, .cdp_soc = { &ops }, .p = &pd };
/* what dp_rx_null_q_desc_handle_li does when txrx_peer is NULL */
static void frame(uint32_t ppdu, uint32_t attn, unsigned len, uint32_t fmt)
{
	qdf_nbuf_t n = calloc(1, sizeof(*n)); bool done;
	live++; n->data = n->buf; n->len = len; n->next = (void *)0x5a5a;      /* stale chain pointer */
	*T(n->data) = (struct tlv){ ppdu, attn, 1, fmt, 2 };
	done = dp_rx_chain_msdus_li(&soc, n, n->data, 0);
	dp_rx_process_invalid_peer(&soc, pd.invalid_peer_head_msdu, 0);
	if (done) { pd.invalid_peer_head_msdu = NULL; pd.invalid_peer_tail_msdu = NULL; }
}
int main(int argc, char **argv)
{
	int sc = atoi(argv[1]), i; (void)argc;
	passthru_nrx_deliver = sc & 1; s23_nrx_log = 40;
	switch (sc >> 1) {
	case 0: for (i = 0; i < 50; i++) frame(7, 7, 200, 0); break;            /* every MPDU complete */
	case 1: for (i = 0; i < 50; i++) frame(7, 9, 200, 0); break;            /* never "done": the panic */
	case 2: for (i = 0; i < 50; i++) frame(i, i % 3 ? i : i + 1, 200, i % 2 ? 0 : 2); break; /* mixed, also ethernet */
	case 3: for (i = 0; i < 50; i++) frame(7, i % 2 ? 7 : 9, 65, 0); break; /* shorter than TLVs + padding */
	case 4: { qdf_nbuf_t h = NULL, t = NULL, n;                             /* a pending list of 3 buffers */
		for (i = 0; i < 3; i++) { n = calloc(1, sizeof(*n)); live++; n->data = n->buf; n->len = 200; T(n->data)->pad = 2; DP_RX_LIST_APPEND(h, t, n); }
		pd.invalid_peer_head_msdu = h; pd.invalid_peer_tail_msdu = t; pd.first_nbuf = true;
		dp_rx_process_invalid_peer(&soc, h, 0); frame(7, 9, 200, 0); frame(7, 7, 200, 0); break; }
	case 5: pas.ref = 0; for (i = 0; i < 50; i++) frame(7, 9, 200, 0); pas.ref = 1; break; /* vdev being deleted */
	}
	printf("nopeer=%u drop=%u freed=%u to_wonder=%d err=%u leaked=%d warnings=%d vdev_ref=%d lock=%d pending=%d\n",
	       in[S23_NRX_NOPEER], in[S23_NRX_DROP], s23_nrx_dropped, wonder, s23_nrx_err, live, warns, pas.ref, pd.vdev_list_lock, !!pd.invalid_peer_head_msdu);
	return live || warns || pas.ref != 1 || pd.vdev_list_lock || pd.invalid_peer_head_msdu || (!passthru_nrx_deliver && wonder);
}
'''
names = ["complete MPDUs", "never done (panic case)", "mixed, ethernet too", "short frames", "list of 3 buffers", "vdev being deleted"]
bad = 0
with tempfile.TemporaryDirectory() as d:
    open(d + "/t.c", "w").write(C)
    subprocess.check_call(["clang" if not os.environ.get("CC") else os.environ["CC"], "-g", "-w", "-fsanitize=address,undefined", "-fno-sanitize=alignment", "-o", d + "/t", d + "/t.c"])
    for sc in range(12):
        r = subprocess.run([d + "/t", str(sc)], capture_output=True, text=True)
        m = re.search(r"ERROR: AddressSanitizer: (\S+)", r.stderr)
        ok = r.returncode == 0 and not m and "runtime error" not in r.stderr
        bad += not ok
        print("%-4s deliver=%d %-24s %s" % ("ok" if ok else "FAIL", sc & 1, names[sc >> 1], m.group(1) if m else r.stdout.strip() or r.stderr[:200]))
sys.exit(1 if bad else 0)
