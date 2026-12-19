// SPDX-License-Identifier: GPL-2.0
/*
 * hpmcucon.c - real tty driver for the RV1103 HPMCU bring-up Linux.
 *
 * The HPMCU has no usable runtime 8250 ttyS0, so this driver surfaces the
 * two SRAM rings used by the ARM-side bridge as a standard tty device:
 *
 *     /dev/ttyHPM0   (tty driver "hpmcu_tty", type serial)
 *
 *   0xFF6F4000 TX ring: HPMCU writes, ARM reads
 *   0xFF6F5000 RX ring: ARM writes, HPMCU reads
 *   each: { u32 head; u32 tail; u8 data[2048]; }
 *
 * TX is written by tty->ops->write into the SRAM ring; write_room reports
 * free space and the RX poll timer calls tty_wakeup() so the tty core can
 * resume writers after the ARM bridge drains bytes.
 *
 * RX is polled every jiffy (10 ms at HZ=100) while the port is active.
 * Polled bytes go through tty_insert_flip_string()/tty_flip_buffer_push(),
 * i.e. the normal tty flip buffers and line discipline.  Consequently the
 * device supports termios, canonical mode, echo, erase/kill, ISIG signals,
 * line editing and hush's own prompt exactly like a serial console.  The
 * ARM side simply needs to move bytes between the rings and its terminal.
 *
 * This is still a bring-up console: no hardware flow control/modem lines,
 * no DMA, and RX is polled rather than interrupt driven.
 */
#include <linux/module.h>
#include <linux/init.h>
#include <linux/io.h>
#include <linux/jiffies.h>
#include <linux/sched.h>
#include <linux/timer.h>
#include <linux/tty.h>
#include <linux/tty_flip.h>
#include <linux/tty_port.h>

#define HPMCUCON_OUT_ADDR	0xFF6F4000UL
#define HPMCUCON_IN_ADDR	0xFF6F5000UL
#define HPMCUCON_CAP		2048
#define HPMCUCON_MASK		(HPMCUCON_CAP - 1)

struct hpmcucon_ring {
	u32 head;
	u32 tail;
	u8 data[HPMCUCON_CAP];
};

static struct tty_driver *hpmcu_tty_driver;
static struct tty_port hpmcu_tty_port;
static struct timer_list hpmcu_rx_timer;

static inline struct hpmcucon_ring __iomem *hpmcu_tx_ring(void)
{
	return (void __iomem *)HPMCUCON_OUT_ADDR;
}

static inline struct hpmcucon_ring __iomem *hpmcu_rx_ring(void)
{
	return (void __iomem *)HPMCUCON_IN_ADDR;
}

/* Bytes queued in a ring (head/tail are free-running u32 counters). */
static inline u32 hpmcu_ring_used(struct hpmcucon_ring __iomem *r)
{
	u32 h = readl(&r->head);
	u32 t = readl(&r->tail);

	return h - t;
}

static int hpmcu_tty_open(struct tty_struct *tty, struct file *filp)
{
	return tty_port_open(&hpmcu_tty_port, tty, filp);
}

static void hpmcu_tty_close(struct tty_struct *tty, struct file *filp)
{
	tty_port_close(&hpmcu_tty_port, tty, filp);
}

static void hpmcu_tty_hangup(struct tty_struct *tty)
{
	tty_port_hangup(&hpmcu_tty_port);
}

static int hpmcu_tty_write(struct tty_struct *tty, const unsigned char *buf,
			   int count)
{
	struct hpmcucon_ring __iomem *r = hpmcu_tx_ring();
	int done = 0;
	u32 h, t;

	while (done < count) {
		h = readl(&r->head);
		t = readl(&r->tail);
		if ((u32)(h - t) >= HPMCUCON_CAP)
			break;		/* tty core retries after write_wakeup */
		writeb(buf[done], &r->data[h & HPMCUCON_MASK]);
		wmb();
		writel(h + 1, &r->head);
		done++;
	}
	return done;
}

static unsigned int hpmcu_tty_write_room(struct tty_struct *tty)
{
	u32 used = hpmcu_ring_used(hpmcu_tx_ring());

	return used >= HPMCUCON_CAP ? 0 : HPMCUCON_CAP - used;
}

static unsigned int hpmcu_tty_chars_in_buffer(struct tty_struct *tty)
{
	return hpmcu_ring_used(hpmcu_tx_ring());
}

static void hpmcu_tty_flush_buffer(struct tty_struct *tty)
{
	/* ARM is the consumer; it will drain up to the published head. */
	tty_wakeup(tty);
}

static void hpmcu_tty_set_termios(struct tty_struct *tty,
				  const struct ktermios *old)
{
	/* Line discipline and tty core implement termios; UART framing is N/A. */
}

/* Poll the RX SRAM ring and feed received bytes into the tty flip buffers. */
static void hpmcu_rx_poll(struct timer_list *unused)
{
	struct hpmcucon_ring __iomem *r = hpmcu_rx_ring();
	struct tty_struct *tty;
	u8 buf[64];
	u32 h, t;
	int n = 0;

	h = readl(&r->head);
	t = readl(&r->tail);
	if ((u32)(h - t) > HPMCUCON_CAP)
		t = h - HPMCUCON_CAP;	/* recover from a producer overrun */
	rmb();
	while (t != h && n < sizeof(buf)) {
		buf[n++] = readb(&r->data[t & HPMCUCON_MASK]);
		t++;
	}
	if (n) {
		/* Publish consumed tail only after reading the data. */
		rmb();
		writel(t, &r->tail);
		tty_insert_flip_string(&hpmcu_tty_port, buf, n);
		tty_flip_buffer_push(&hpmcu_tty_port);
	}

	tty = hpmcu_tty_port.tty;
	if (tty)
		tty_wakeup(tty);	/* TX space may have been freed by ARM */

	mod_timer(&hpmcu_rx_timer, jiffies + 1);
}

static int hpmcu_tty_activate(struct tty_port *port, struct tty_struct *tty)
{
	/* Start the 10 ms RX poll timer when the first user opens the tty. */
	mod_timer(&hpmcu_rx_timer, jiffies + 1);
	return 0;
}

static void hpmcu_tty_shutdown(struct tty_port *port)
{
	del_timer_sync(&hpmcu_rx_timer);
}

static const struct tty_port_operations hpmcu_tty_port_ops = {
	.activate = hpmcu_tty_activate,
	.shutdown = hpmcu_tty_shutdown,
};

static const struct tty_operations hpmcu_tty_ops = {
	.open		= hpmcu_tty_open,
	.close		= hpmcu_tty_close,
	.hangup		= hpmcu_tty_hangup,
	.write		= hpmcu_tty_write,
	.write_room	= hpmcu_tty_write_room,
	.chars_in_buffer = hpmcu_tty_chars_in_buffer,
	.flush_buffer	= hpmcu_tty_flush_buffer,
	.set_termios	= hpmcu_tty_set_termios,
};

static int __init hpmcu_tty_init(void)
{
	struct hpmcucon_ring __iomem *tx = hpmcu_tx_ring();
	struct hpmcucon_ring __iomem *rx = hpmcu_rx_ring();
	struct tty_driver *driver;
	int ret;

	writel(0, &tx->head);
	writel(0, &tx->tail);
	writel(0, &rx->head);
	writel(0, &rx->tail);
	wmb();

	tty_port_init(&hpmcu_tty_port);
	hpmcu_tty_port.ops = &hpmcu_tty_port_ops;
	timer_setup(&hpmcu_rx_timer, hpmcu_rx_poll, 0);

	driver = tty_alloc_driver(1, TTY_DRIVER_RESET_TERMIOS |
				  TTY_DRIVER_REAL_RAW);
	if (IS_ERR(driver)) {
		ret = PTR_ERR(driver);
		goto err_port;
	}
	driver->driver_name = "hpmcu_tty";
	driver->name = "ttyHPM";
	driver->major = 0;
	driver->minor_start = 0;
	driver->type = TTY_DRIVER_TYPE_SERIAL;
	driver->subtype = SERIAL_TYPE_NORMAL;
	driver->init_termios = tty_std_termios;
	tty_set_operations(driver, &hpmcu_tty_ops);
	tty_port_link_device(&hpmcu_tty_port, driver, 0);

	ret = tty_register_driver(driver);
	if (ret) {
		pr_err("hpmcucon: tty_register_driver failed: %d\n", ret);
		tty_driver_kref_put(driver);
		goto err_port;
	}
	hpmcu_tty_driver = driver;
	pr_info("hpmcucon: ttyHPM0 registered (tty_port + flip buffers, RX poll 10ms, SRAM rings %#lx/%#lx)\n",
		HPMCUCON_OUT_ADDR, HPMCUCON_IN_ADDR);
	return 0;

err_port:
	tty_port_destroy(&hpmcu_tty_port);
	return ret;
}

device_initcall(hpmcu_tty_init);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("HPMCU SRAM polling tty driver (ttyHPM0)");
