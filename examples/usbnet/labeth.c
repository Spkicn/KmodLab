// SPDX-License-Identifier: GPL-2.0-only
/* A synthetic USB Ethernet device. One bulk exchange per transmitted frame. */
#include <linux/etherdevice.h>
#include <linux/module.h>
#include <linux/usb.h>

struct labeth {
	struct net_device *net;
	struct usb_device *usb;
	struct work_struct exchange;
	struct sk_buff *pending;
	u8 *buffer;
};

/* USB may sleep. Keep the single transmit queue stopped until IN completes. */
static void labeth_exchange(struct work_struct *work)
{
	struct labeth *port = container_of(work, struct labeth, exchange);
	struct net_device *net = port->net;
	struct sk_buff *tx = port->pending, *rx;
	int actual, ret;

	port->pending = NULL;
	if (tx->len > ETH_FRAME_LEN ||
	    skb_copy_bits(tx, 0, port->buffer, tx->len))
		goto tx_error;
	ret = usb_bulk_msg(port->usb, usb_sndbulkpipe(port->usb, 1),
			   port->buffer, tx->len, &actual, 2000);
	if (ret || actual != tx->len)
		goto tx_error;
	DEV_STATS_INC(net, tx_packets);
	DEV_STATS_ADD(net, tx_bytes, actual);

	ret = usb_bulk_msg(port->usb, usb_rcvbulkpipe(port->usb, 2),
			   port->buffer, ETH_FRAME_LEN, &actual, 2000);
	if (ret || (actual && (actual < ETH_HLEN || actual > net->mtu + ETH_HLEN))) {
		DEV_STATS_INC(net, rx_errors);
		goto drop;
	}
	/* The model uses a successful zero-length IN to signal a lost reply. */
	if (!actual)
		goto drop;
	rx = netdev_alloc_skb_ip_align(net, actual);
	if (!rx)
		goto drop;
	skb_put_data(rx, port->buffer, actual);
	rx->protocol = eth_type_trans(rx, net);
	DEV_STATS_INC(net, rx_packets);
	DEV_STATS_ADD(net, rx_bytes, actual);
	netif_rx(rx);
	goto done;

tx_error:
	DEV_STATS_INC(net, tx_errors);
	goto done;
drop:
	DEV_STATS_INC(net, rx_dropped);
done:
	dev_kfree_skb(tx);
	if (netif_running(net))
		netif_wake_queue(net);
}

static netdev_tx_t labeth_xmit(struct sk_buff *skb, struct net_device *net)
{
	struct labeth *port = netdev_priv(net);

	netif_stop_queue(net);
	port->pending = skb;
	schedule_work(&port->exchange);
	return NETDEV_TX_OK;
}

static int labeth_open(struct net_device *net)
{
	netif_carrier_on(net);
	netif_start_queue(net);
	return 0;
}

static int labeth_stop(struct net_device *net)
{
	struct labeth *port = netdev_priv(net);

	netif_tx_disable(net);
	netif_carrier_off(net);
	cancel_work_sync(&port->exchange);
	dev_kfree_skb(port->pending);
	port->pending = NULL;
	return 0;
}

static const struct net_device_ops ops = {
	.ndo_open = labeth_open,
	.ndo_stop = labeth_stop,
	.ndo_start_xmit = labeth_xmit,
	.ndo_validate_addr = eth_validate_addr,
};

static int labeth_probe(struct usb_interface *intf,
			const struct usb_device_id *id)
{
	static const u8 address[ETH_ALEN] = { 0x02, 0, 0, 0, 0, 1 };
	struct net_device *net;
	struct labeth *port;
	int ret;

	net = alloc_etherdev(sizeof(*port));
	if (!net)
		return -ENOMEM;
	port = netdev_priv(net);
	port->buffer = devm_kmalloc(&intf->dev, ETH_FRAME_LEN, GFP_KERNEL);
	if (!port->buffer) {
		free_netdev(net);
		return -ENOMEM;
	}
	port->net = net;
	port->usb = interface_to_usbdev(intf);
	INIT_WORK(&port->exchange, labeth_exchange);
	SET_NETDEV_DEV(net, &intf->dev);
	strscpy(net->name, "kml%d", IFNAMSIZ);
	net->netdev_ops = &ops;
	eth_hw_addr_set(net, address);
	netif_carrier_off(net);
	ret = register_netdev(net);
	if (ret) {
		free_netdev(net);
		return ret;
	}
	usb_set_intfdata(intf, net);
	return 0;
}

static void labeth_disconnect(struct usb_interface *intf)
{
	struct net_device *net = usb_get_intfdata(intf);

	usb_set_intfdata(intf, NULL);
	unregister_netdev(net);
	free_netdev(net);
}

static const struct usb_device_id ids[] = {
	{ USB_DEVICE(0xf055, 0x0007) },
	{ }
};
MODULE_DEVICE_TABLE(usb, ids);

static struct usb_driver labeth_driver = {
	.name = KBUILD_MODNAME,
	.id_table = ids,
	.probe = labeth_probe,
	.disconnect = labeth_disconnect,
};

module_usb_driver(labeth_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab synthetic USB Ethernet driver");
