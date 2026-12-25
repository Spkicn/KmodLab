// SPDX-License-Identifier: GPL-2.0-only
/* The guest's virtual Ethernet interface drops all outgoing frames. */
#include <linux/etherdevice.h>
#include <linux/module.h>
#include <linux/netdevice.h>

static struct net_device *labdev;

static int lab_open(struct net_device *dev)
{
	netif_start_queue(dev);
	return 0;
}

static int lab_stop(struct net_device *dev)
{
	netif_stop_queue(dev);
	return 0;
}

static netdev_tx_t lab_xmit(struct sk_buff *skb, struct net_device *dev)
{
	dev_kfree_skb_any(skb);
	return NETDEV_TX_OK;
}

static const struct net_device_ops lab_ops = {
	.ndo_open = lab_open,
	.ndo_stop = lab_stop,
	.ndo_start_xmit = lab_xmit,
};

static int __init lab_init(void)
{
	int ret;

	labdev = alloc_netdev(0, "lab%d", NET_NAME_ENUM, ether_setup);
	if (!labdev)
		return -ENOMEM;

	labdev->netdev_ops = &lab_ops;
	eth_hw_addr_random(labdev);
	ret = register_netdev(labdev);
	if (ret)
		free_netdev(labdev);
	return ret;
}

static void __exit lab_exit(void)
{
	unregister_netdev(labdev);
	free_netdev(labdev);
}

module_init(lab_init);
module_exit(lab_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab disposable virtual Ethernet interface");
