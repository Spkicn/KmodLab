// SPDX-License-Identifier: GPL-2.0-only
/* Verify a synthetic test file through the kernel firmware loader. */
#include <linux/device.h>
#include <linux/firmware.h>
#include <linux/module.h>
#include <linux/string.h>

#define LABFW_FILE "kmodlab/message.txt"

static int __init labfw_init(void)
{
	static const char expected[] = "KmodLab firmware fixture v1\n";
	const struct firmware *fw;
	struct device *dev;
	int ret;

	dev = root_device_register("labfw");
	if (IS_ERR(dev))
		return PTR_ERR(dev);

	ret = request_firmware(&fw, LABFW_FILE, dev);
	if (!ret) {
		if (fw->size != sizeof(expected) - 1 ||
		    memcmp(fw->data, expected, fw->size))
			ret = -EINVAL;
		else
			dev_info(dev, "verified firmware via request_firmware\n");
		release_firmware(fw);
	}
	root_device_unregister(dev);
	return ret;
}

static void __exit labfw_exit(void)
{
}

module_init(labfw_init);
module_exit(labfw_exit);
MODULE_FIRMWARE(LABFW_FILE);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab synthetic firmware loader test");
