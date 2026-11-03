#!/bin/sh
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
die() { echo "WORKSPACE-INSTALL-ERROR: $*" >/dev/console; exec /bin/sh; }
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
modprobe isofs || die 'ISO filesystem module unavailable'
mkdir -p /seed /newroot
for count in 1 2 3 4 5; do [ -b /dev/vdb ] && break; sleep 1; done
mount -t iso9660 -o ro /dev/vdb /seed || die 'Private seed unavailable'
cd /seed
sha256sum -c root-tar.sha256 || die 'Root archive checksum failed'
# This installer is used only before host provisioning is confirmed. It never
# overwrites a disk containing a filesystem, including an interrupted install.
if blkid /dev/vda >/dev/null 2>&1; then die 'Refusing to format a nonempty guest disk'; fi
echo 'WORKSPACE: creating the guest filesystem with Ubuntu tools' >/dev/console
mke2fs -F -m 1 -t ext4 -L cloudimg-rootfs -O metadata_csum,^orphan_file,^metadata_csum_seed -E lazy_itable_init=0,lazy_journal_init=0 /dev/vda || die 'Guest format failed'
mount -t ext4 /dev/vda /newroot || die 'Guest mount failed'
tar --numeric-owner --xattrs --xattrs-include='*' -xpf /seed/ubuntu-root.tar -C /newroot || die 'Guest extraction failed'
echo 'LABEL=cloudimg-rootfs / ext4 defaults,errors=remount-ro 0 1' >/newroot/etc/fstab
cp -a /lib/modules /newroot/lib/ || die 'Kernel module copy failed'
cp -r /seed/bootstrap/. /newroot/ || die 'Bootstrap copy failed'
/usr/sbin/chroot /newroot /usr/sbin/depmod -a || die 'Guest module index failed'
chmod 755 /newroot/usr/local/lib/workspace-socket-proxy.py
chmod 700 /newroot/usr/local/lib/workspace-console-maintenance.py /newroot/usr/local/sbin/workspace-guest-setup
chmod 644 /newroot/etc/systemd/system/workspace-proxy.service /newroot/etc/systemd/system/workspace-maintenance.service /newroot/etc/apt/apt.conf.d/99workspace-browser-proxy
mkdir -p /newroot/etc/systemd/system/multi-user.target.wants /newroot/var/lib
ln -s ../workspace-proxy.service /newroot/etc/systemd/system/multi-user.target.wants/workspace-proxy.service
ln -s ../workspace-maintenance.service /newroot/etc/systemd/system/multi-user.target.wants/workspace-maintenance.service
ln -snf /dev/null /newroot/etc/systemd/system/systemd-networkd-wait-online.service
ln -snf /dev/null /newroot/etc/systemd/system/apt-daily.timer
ln -snf /dev/null /newroot/etc/systemd/system/apt-daily-upgrade.timer
ln -snf /dev/null /newroot/etc/systemd/system/ssh.service
ln -snf /usr/share/zoneinfo/Asia/Singapore /newroot/etc/localtime
echo Asia/Singapore >/newroot/etc/timezone
touch /newroot/var/lib/workspace-browser-os-installed
sync
umount /newroot || die 'Guest unmount failed'
cd /
umount /seed
umount /dev
umount /sys
umount /proc
echo 'WORKSPACE: Linux-native installation complete'
exec /init.original
