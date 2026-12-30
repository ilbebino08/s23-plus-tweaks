#!/usr/bin/env python3
"""Run the driver's real timed-filter code (pas_ndi_nrx_b.py, wma_data.c part) on the build machine with a fake clock,
fake work queue and fake firmware.  nrxfilter-hosttest.py <dir with the patched wma_data.c>"""
import subprocess, sys, tempfile

s = open(sys.argv[1] + "/wma_data.c").read()
body = s[s.index("/* S23_RXF: native RX MAC filter"):]
body = "\n".join(l for l in body.splitlines() if not l.startswith("#include"))
C = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <errno.h>
#include <stdarg.h>
enum { HZ = 250, PAGE_SIZE = 4096, QDF_MAC_ADDR_SIZE = 6, QDF_MODULE_ID_WMA = 1, QDF_MODULE_ID_SOC, WMI_VDEV_TYPE_NDI = 7, QDF_PASSTHRU_MODE = 17, WMI_HOST_PEER_AUTHORIZE = 3, OL_TXRX_PEER_STATE_AUTH = 4, wmi_vdev_param_rx_decap_type = 91, htt_cmn_pkt_type_raw = 0 };
typedef int QDF_STATUS; enum { QDF_STATUS_SUCCESS, QDF_STATUS_E_FAILURE = 16 };
#define QDF_IS_STATUS_ERROR(x) ((x) != 0)
typedef struct { int counter; } atomic_t; typedef int spinlock_t;
#define ATOMIC_INIT(x) { x }
struct mutex { int l; }; struct work_struct { int x; }; struct kernel_param { int x; };
struct delayed_work { void (*fn)(struct work_struct *); long due; };
struct kernel_param_ops { int (*set)(const char *, const struct kernel_param *); int (*get)(char *, const struct kernel_param *); };
struct wlan_objmgr_psoc { int x; }; struct wlan_objmgr_vdev { uint8_t mac[6]; int opmode; };
struct node { struct wlan_objmgr_vdev *vdev; uint32_t type; };
typedef struct { int max_bssid; struct node *interfaces; void *wmi_handle; } *tp_wma_handle;
struct set_rx_mac_filter { uint8_t vdev_id, mac[6]; uint32_t freq; bool set; };
static unsigned long jiffies = 1000; static long now_due = -1; static int locked, irq, bug;
#define DEFINE_SPINLOCK(n) spinlock_t n
#define DEFINE_MUTEX(n) struct mutex n
#define DECLARE_DELAYED_WORK(n, f) struct delayed_work n = { f, -1 }
#define spin_lock_irqsave(l, f) (irq++, (f) = 0)
#define spin_unlock_irqrestore(l, f) (irq--, (void)(f))
#define mutex_lock(m) do { if ((m)->l++) { bug++; puts("deadlock"); } locked++; } while (0)
#define mutex_unlock(m) ((m)->l--, locked--)
#define system_wq 0
#define mod_delayed_work(q, w, d) ((w)->due = (long)jiffies + (long)(d))
static void cancel_delayed_work_sync(struct delayed_work *w) { if (locked) { bug++; puts("cancel_sync under the mutex"); } w->due = -1; }
#define msecs_to_jiffies(m) ((m) * HZ / 1000)
#define atomic_set(p, v) ((p)->counter = (v))
#define atomic_read(p) ((p)->counter)
static int atomic_xchg(atomic_t *p, int v) { int o = p->counter; p->counter = v; return o; }
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define smp_mb() ((void)0)
#define time_before(a, b) ((long)((a) - (b)) < 0)
#define DIV_ROUND_UP(a, b) (((a) + (b) - 1) / (b))
#define scnprintf snprintf
#define pr_info(...) ((void)0)
#define module_param(...)
#define module_param_cb(...)
#define MODULE_PARM_DESC(...)
#define qdf_mem_copy memcpy
static int kstrtouint(const char *s, int b, unsigned *r) { char *e; *r = strtoul(s, &e, b); return e == s || (*e && *e != '\n') || *s == '-' ? -EINVAL : 0; }
static struct wlan_objmgr_vdev vd = { { 0x9e, 1, 2, 3, 4, 5 }, QDF_PASSTHRU_MODE }; static struct node nodes[3] = { { 0 }, { &vd, 7 }, { 0 } };
static __typeof__(*(tp_wma_handle)0) W = { 3, nodes, 0 };
static void *cds_get_context(int m) { return &W; }
static bool cds_is_driver_recovering(void) { return false; }
#define wlan_vdev_mlme_get_opmode(v) ((v)->opmode)
#define wlan_vdev_mlme_get_macaddr(v) ((v)->mac)
static int sent_on, sent_off, fail_off, fail_on, auth, fw_on; static unsigned foreign = 1, rearm; static uint32_t on_freq;
static int s23_unmap_during_on; void s23_nrxf_peer_gone(void);
static QDF_STATUS wmi_unified_set_mac_addr_rx_filter(void *h, struct set_rx_mac_filter *p)
{ if (irq) { bug++; puts("WMI under a spinlock"); }
  if (p->set) { if (fail_on) return 16; sent_on++; fw_on++; on_freq = p->freq; if (s23_unmap_during_on) { foreign = 0; s23_nrxf_peer_gone(); } }
  else { if (fail_off) { fail_off--; return 16; } sent_off++; fw_on--; if (p->freq != on_freq) { bug++; puts("off on another channel"); } }
  return 0; }
static bool cdp_find_peer_exist_on_vdev(void *s, uint8_t v, uint8_t *m) { return m[0] == 0xf6; }
static QDF_STATUS wma_set_peer_param(tp_wma_handle w, uint8_t *m, int p, int v, int id) { auth++; return 0; }
static void cdp_peer_state_update(void *s, uint8_t *m, int st) { }
static QDF_STATUS wma_vdev_set_param(void *h, uint32_t id, uint32_t p, uint32_t v) { return 0; }
void s23_nrx_log_rearm(void);
void s23_nrx_log_rearm(void) { rearm++; }
unsigned int s23_nrx_foreign(uint8_t v, uint8_t *mac);
unsigned int s23_nrx_foreign(uint8_t v, uint8_t *mac) { if (mac && foreign) memset(mac, 0xf6, 6); return foreign; }
''' + body + r'''
static void run(double secs) { unsigned long end = jiffies + secs * HZ; for (; jiffies != end; jiffies++) if (s23_nrxf_dw.due >= 0 && (long)jiffies >= s23_nrxf_dw.due) { s23_nrxf_dw.due = -1; s23_nrxf_work(0); } }
static int w(const char *v) { return s23_nrxf_param_set(v, 0); }
static int left(void) { char b[4096]; s23_nrxf_param_get(b, 0); return atoi(b); }
static int fails;
#define CK(n, c) do { bool ok_ = (c) && !bug; printf("%-4s %s\n", ok_ ? "ok" : "FAIL", n); fails += !ok_; bug = 0; } while (0)
#define OFF(r) (!strcmp(s23_nrxf_why[s23_nrxf_last], r) && fw_on == 0 && !s23_nrxf_on && left() == 0)
int main(void)
{
	passthru_rx_filter = false;
	CK("refused without a session", w("5\n") == -ENODEV && !sent_on);
	s23_pas_rx_filter_set(1, 5220);
	CK("a session alone sends nothing", !sent_on && !sent_off);
	CK("bad values refused", w("301") == -EINVAL && w("-1") == -EINVAL && w("x") == -EINVAL && !sent_on);
	foreign = 0; CK("refused without a foreign peer", w("5") == -ENOLINK && !sent_on && !s23_nrxf_on); foreign = 1;
	passthru_rx_filter = true; CK("refused with the old filter param", w("5") == -EBUSY && !sent_on); passthru_rx_filter = false;
	fail_on = 1; CK("send error leaves it off", w("5") == -EIO && !s23_nrxf_on); fail_on = 0;
	CK("on", w("5") == 0 && fw_on == 1 && left() == 5 && !auth); s23_pas_rx_filter_reply(0, 1, 1);
	CK("second on refused", w("5") == -EALREADY && sent_on == 1);
	run(4.9); CK("still on at 4.9 s", fw_on == 1 && left() == 1);
	run(0.2); CK("timer switches it off", OFF("timer") && sent_off == 1); s23_pas_rx_filter_reply(0, 1, 1);
	w("60"); s23_pas_rx_filter_reply(0, 1, 1); run(2); w("0"); CK("user off", OFF("user")); s23_pas_rx_filter_reply(0, 1, 1); run(70); CK("the late timer does nothing", fw_on == 0 && sent_off == 2);
	w("60"); s23_pas_rx_filter_reply(0, 1, 1); foreign = 0; s23_nrxf_peer_gone(); run(0.1); CK("peer gone", OFF("peer-gone")); foreign = 1; s23_pas_rx_filter_reply(0, 1, 1);
	s23_unmap_during_on = 1; w("60"); run(0.1); CK("peer gone while switching on", OFF("peer-gone")); s23_unmap_during_on = 0; foreign = 1; s23_pas_rx_filter_reply(0, 1, 1); s23_pas_rx_filter_reply(0, 1, 1);
	w("60"); s23_pas_rx_filter_reply(0, 1, 0); run(0.1); CK("rejected by the firmware", OFF("rejected")); s23_pas_rx_filter_reply(0, 1, 0);
	w("60"); s23_pas_rx_filter_reply(0, 1, 1); s23_nrxf_channel(); CK("channel change: off on the old channel", OFF("channel") && w("5") == -ENODEV); s23_pas_rx_filter_set(1, 5745); s23_pas_rx_filter_reply(0, 1, 1);
	passthru_nrx_auth = true; w("60"); CK("auth only when asked", auth == 1 && on_freq == 5745); s23_pas_rx_filter_reply(0, 1, 1); passthru_nrx_auth = false;
	fail_off = 3; w("0"); run(0.5); CK("off is retried", s23_nrxf_on); run(0.5); CK("off after 3 send errors", OFF("user")); s23_pas_rx_filter_reply(0, 1, 1);
	w("60"); s23_pas_rx_filter_clear(); CK("stop: off, no work left", OFF("stop") && s23_nrxf_dw.due < 0 && w("5") == -ENODEV);
	s23_nrxf_unload(); CK("unload with nothing on", fw_on == 0 && s23_nrxf_dw.due < 0);
	return fails;
}
'''
with tempfile.TemporaryDirectory() as d:
    open(d + "/t.c", "w").write(C)
    subprocess.check_call(["gcc", "-g", "-w", "-fsanitize=address,undefined", "-o", d + "/t", d + "/t.c"])
    sys.exit(subprocess.run([d + "/t"]).returncode)
