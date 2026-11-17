#!/bin/bash
# Runs only inside the fresh no-NIC Linux guest, via cloud-init.
set -euo pipefail
exec >>/var/log/workspace-setup.log 2>&1
export DEBIAN_FRONTEND=noninteractive
export http_proxy=http://127.0.0.1:18791 https_proxy=http://127.0.0.1:18791
export HTTP_PROXY=$http_proxy HTTPS_PROXY=$https_proxy
export no_proxy=localhost,127.0.0.1,::1 NO_PROXY=localhost,127.0.0.1,::1
test "$(id -u browser)" = 1000
systemctl daemon-reload
systemctl enable --now workspace-maintenance.service workspace-proxy.service
for count in $(seq 1 150); do
  [ -f /run/workspace-host-time-ready ] && break
  sleep .2
done
test -f /run/workspace-host-time-ready
apt-get -o APT::Update::Error-Mode=any -o DPkg::Lock::Timeout=300 update
apt-get -o DPkg::Lock::Timeout=300 install -y --no-install-recommends \
  xserver-xorg-core xserver-xorg-input-libinput xserver-xorg-video-fbdev \
  lightdm lightdm-gtk-greeter openbox dbus-x11 xterm x11-xserver-utils \
  spice-vdagent gnome-keyring seahorse libsecret-tools \
  curl ca-certificates gnupg openssh-client git locales fonts-dejavu-core fonts-wqy-zenhei \
  libxtst6 libx11-xcb1 libgtk-3-0t64 libnss3 xfce4-terminal
locale-gen en_SG.UTF-8
update-locale LANG=en_SG.UTF-8
mkdir -p /etc/lightdm/lightdm.conf.d /etc/X11/xorg.conf.d /etc/systemd/system/lightdm.service.d
cat >/etc/lightdm/lightdm.conf.d/50-workspace.conf <<'EOF'
[Seat:*]
autologin-user=browser
autologin-user-timeout=0
user-session=openbox
xserver-command=X -nolisten tcp
EOF
cat >/etc/X11/xorg.conf.d/20-workspace-virtio.conf <<'EOF'
Section "Device"
  Identifier "WorkspaceVirtio"
  Driver "modesetting"
  Option "AccelMethod" "none"
EndSection
EOF
cat >/usr/local/sbin/workspace-wait-for-clock <<'EOF'
#!/bin/sh
while [ ! -f /run/workspace-host-time-ready ]; do sleep .2; done
EOF
chmod 755 /usr/local/sbin/workspace-wait-for-clock
cat >/etc/systemd/system/lightdm.service.d/50-workspace-clock.conf <<'EOF'
[Unit]
After=apparmor.service
[Service]
ExecStartPre=/usr/bin/timeout 90 /usr/local/sbin/workspace-wait-for-clock
EOF
mkdir -p /home/browser/.config/openbox /home/browser/Workspace /var/empty/workspace-clipboard
cp /usr/local/share/workspace/*.html /home/browser/
cat >/home/browser/.config/openbox/autostart <<'EOF'
/usr/local/bin/workspace-input-setup >/dev/null 2>&1
/usr/bin/gnome-keyring-daemon --start --components=secrets,pkcs11 >/dev/null 2>&1 &
if command -v google-chrome-stable >/dev/null; then
  /usr/local/bin/workspace-browser file:///home/browser/browser-check.html &
else
  /usr/bin/xterm -T 'Workspace Terminal' &
fi
EOF
cat >/home/browser/.config/openbox/menu.xml <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<openbox_menu xmlns="http://openbox.org/3.4/menu"><menu id="root-menu" label="Workspace">
<item label="Workspace Browser"><action name="Execute"><command>/usr/local/bin/workspace-browser</command></action></item>
<item label="Workspace Desktop"><action name="Execute"><command>/usr/local/bin/workspace-desktop</command></action></item>
<item label="Workspace Terminal"><action name="Execute"><command>/usr/bin/xterm -T 'Workspace Terminal'</command></action></item>
<item label="终端"><action name="Execute"><command>xfce4-terminal --title=终端</command></action></item>
</menu></openbox_menu>
EOF
mkdir -p /home/browser/.config/google-chrome/NativeMessagingHosts /home/browser/.config/workspace-chrome
ln -s /home/browser/.config/google-chrome/NativeMessagingHosts /home/browser/.config/workspace-chrome/NativeMessagingHosts
mkdir -p /usr/share/applications
cat >/usr/share/applications/workspace-browser.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Workspace Browser
Exec=/usr/local/bin/workspace-browser %U
Terminal=false
MimeType=text/html;x-scheme-handler/http;x-scheme-handler/https;
Categories=Network;
EOF
cat >/home/browser/.config/mimeapps.list <<'EOF'
[Default Applications]
text/html=workspace-browser.desktop
x-scheme-handler/http=workspace-browser.desktop
x-scheme-handler/https=workspace-browser.desktop
EOF
chmod 755 /home/browser/.config/openbox/autostart
if ! grep -q '# workspace fixed proxy' /home/browser/.bashrc 2>/dev/null; then
  cat >>/home/browser/.bashrc <<'EOF'

# workspace fixed proxy
export http_proxy=http://127.0.0.1:18791
export https_proxy=http://127.0.0.1:18791
export HTTP_PROXY=http://127.0.0.1:18791
export HTTPS_PROXY=http://127.0.0.1:18791
export no_proxy=localhost,127.0.0.1,::1
export NO_PROXY=localhost,127.0.0.1,::1
EOF
fi
chown -R browser:browser /home/browser
cat >>/etc/environment <<'EOF'
http_proxy="http://127.0.0.1:18791"
https_proxy="http://127.0.0.1:18791"
HTTP_PROXY="http://127.0.0.1:18791"
HTTPS_PROXY="http://127.0.0.1:18791"
no_proxy="localhost,127.0.0.1,::1"
NO_PROXY="localhost,127.0.0.1,::1"
EOF
systemctl daemon-reload
systemctl enable --now spice-vdagentd.socket workspace-clipboard-agent.service workspace-input-channel.service
systemctl enable lightdm
systemctl unmask apt-daily.timer apt-daily-upgrade.timer
systemctl start apt-daily.timer apt-daily-upgrade.timer || true
systemctl restart lightdm
touch /etc/cloud/cloud-init.disabled
date -u +%FT%TZ >/var/lib/workspace-setup-complete
# No login, Terms acceptance, password creation or SSH key sharing is automated.
