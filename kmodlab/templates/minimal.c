// SPDX-License-Identifier: GPL-2.0-only
#include <linux/module.h>

static int __init demo_init(void)
{
	pr_info("%s loaded\n", KBUILD_MODNAME);
	return 0;
}

static void __exit demo_exit(void)
{
	pr_info("%s unloaded\n", KBUILD_MODNAME);
}

module_init(demo_init);
module_exit(demo_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Minimal KmodLab module");
