// SPDX-License-Identifier: GPL-2.0-only
/* Guest-only Ethernet test fixture. Loaded after the modeled NIC is up. */
#include <linux/delay.h>
#include <linux/etherdevice.h>
#include <linux/if_arp.h>
#include <linux/module.h>
#include <net/net_namespace.h>

#define LAB_TYPE 0x88b5
static char *iface, *plan;
static unsigned int size;
static int result;
module_param(result, int, 0444);
module_param(iface, charp, 0);
module_param(plan, charp, 0);
module_param(size, uint, 0);

static const u8 peer[ETH_ALEN] = { 0x02, 0, 0, 0, 0, 2 };
static atomic_t delivered = ATOMIC_INIT(0);
static atomic_t invalid = ATOMIC_INIT(0);
static unsigned int expected;
static int mismatch = -1;

static int receive(struct sk_buff *skb, struct net_device *dev,
		   struct packet_type *pt, struct net_device *orig)
{
	unsigned int seq = READ_ONCE(expected);
	struct ethhdr *hdr;
	unsigned int i;

	if (!seq || skb->len != size - ETH_HLEN ||
	    !skb_mac_header_was_set(skb) || skb_headroom(skb) < ETH_HLEN ||
	    skb_mac_header(skb) != skb->data - ETH_HLEN)
		goto bad;
	hdr = eth_hdr(skb);
	if (!ether_addr_equal(hdr->h_dest, dev->dev_addr) ||
	    !ether_addr_equal(hdr->h_source, peer) || skb_linearize(skb))
		goto bad;
	for (i = 0; i < skb->len; i++) {
		if (skb->data[i] != (u8)(seq + i)) {
			WRITE_ONCE(mismatch, (int)i + ETH_HLEN);
			goto bad;
		}
	}
	atomic_inc(&delivered);
	consume_skb(skb);
	return NET_RX_SUCCESS;
bad:
	atomic_inc(&invalid);
	kfree_skb(skb);
	return NET_RX_DROP;
}

static struct packet_type listener = {
	.type = cpu_to_be16(LAB_TYPE),
	.func = receive,
};

static int transmit(struct net_device *dev, unsigned int seq)
{
	struct sk_buff *skb;
	struct ethhdr *hdr;
	u8 *payload;
	unsigned int i;
	int ret;

	skb = alloc_skb(LL_RESERVED_SPACE(dev) + size + dev->needed_tailroom, GFP_KERNEL);
	if (!skb)
		return -ENOMEM;
	skb_reserve(skb, LL_RESERVED_SPACE(dev));
	skb->dev = dev;
	skb->protocol = htons(LAB_TYPE);
	skb_reset_mac_header(skb);
	hdr = skb_put(skb, ETH_HLEN);
	ether_addr_copy(hdr->h_dest, peer);
	ether_addr_copy(hdr->h_source, dev->dev_addr);
	hdr->h_proto = skb->protocol;
	skb_reset_network_header(skb);
	payload = skb_put(skb, size - ETH_HLEN);
	for (i = 0; i < size - ETH_HLEN; i++)
		payload[i] = seq + i;
	ret = dev_queue_xmit(skb);
	return net_xmit_eval(ret) ? -EIO : 0;
}

static int __init check_init(void)
{
	struct rtnl_link_stats64 base, now;
	struct net_device *dev;
	unsigned int i, good = 0, lost = 0;
	int ret = 0;

	if (!iface || !plan || !*plan || strlen(plan) > 64 ||
	    size < ETH_ZLEN || size > ETH_FRAME_LEN)
		return -EINVAL;
	dev = dev_get_by_name(&init_net, iface);
	if (!dev)
		return -ENODEV;
	if (dev->type != ARPHRD_ETHER || !netif_running(dev) ||
	    !netif_carrier_ok(dev) || size > dev->mtu + ETH_HLEN) {
		ret = -ENETDOWN;
		goto put;
	}
	listener.dev = dev;
	dev_get_stats(dev, &base);
	dev_add_pack(&listener);
	for (i = 0; plan[i]; i++) {
		unsigned long deadline = jiffies + 3 * HZ;
		bool echo = plan[i] == 'E';

		if (echo)
			good++;
		else
			lost++;
		WRITE_ONCE(expected, echo ? i + 1 : 0);
		ret = transmit(dev, i + 1);
		if (ret)
			break;
		for (;;) {
			dev_get_stats(dev, &now);
			if (atomic_read(&invalid) || atomic_read(&delivered) > good) {
				ret = -EBADMSG;
				break;
			}
			if (atomic_read(&delivered) == good &&
			    now.rx_dropped - base.rx_dropped >= lost)
				break;
			if (time_after_eq(jiffies, deadline)) {
				ret = -ETIMEDOUT;
				break;
			}
			msleep(5);
		}
		if (ret)
			break;
	}
	dev_remove_pack(&listener);
	if (atomic_read(&invalid) || atomic_read(&delivered) != good)
		ret = ret ? ret : -EBADMSG;
	if (mismatch >= 0)
		pr_err("KML_FAIL Ethernet frame %u mismatch at byte %d\n", i + 1, mismatch);
	else if (ret)
		pr_err("KML_FAIL Ethernet frame %u error %d\n", i + 1, ret);
put:
	dev_put(dev);
	/* Publish the test result independently of module loading and its retries. */
	result = ret;
	return 0;
}

static void __exit check_exit(void)
{
}

module_init(check_init);
module_exit(check_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab in-guest Ethernet frame verifier");
