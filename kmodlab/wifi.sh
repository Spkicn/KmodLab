#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Sourced by guest init only. Both radios are simulated inside one disposable VM.
[ "$$" = 1 ] && [ -f /wifi.sh ] || exit 1
mkdir -p /run /var/run /tmp /etc || fail wifi-directories
cat > /ap.conf <<'EOF'
interface=wlan0
driver=nl80211
ssid=KmodLab
hw_mode=g
channel=1
auth_algs=1
wpa=0
EOF
cat > /dhcp.conf <<'EOF'
interface wlan0
start 192.0.2.2
end 192.0.2.2
max_leases 1
lease_file /leases
pidfile /dhcp.pid
option subnet 255.255.255.0
option router 192.0.2.1
EOF
cat > /lease.sh <<'EOF'
#!/bin/sh
[ "$1" = bound ] || exit 0
[ "$interface" = wlan1 ] && [ "$ip" = 192.0.2.2 ] && [ "$serverid" = 192.0.2.1 ] || exit 1
ip addr add "$ip/24" dev "$interface" && touch /lease-ok
EOF
chmod +x /lease.sh
touch /leases
for iface in wlan0 wlan1; do
    [ "$(readlink -f "/sys/class/net/$iface/device/driver/module")" = /sys/module/mac80211_hwsim ] ||
        fail "wifi-radio $iface"
done
unshare -n sleep 600 &
peer=$!
sta() { nsenter -t "$peer" -n -- "$@"; }
tries=0
while [ "$(readlink /proc/$peer/ns/net)" = "$(readlink /proc/1/ns/net)" ]; do
    tries=$((tries + 1))
    [ "$tries" -lt 50 ] || fail wifi-namespace
    usleep 50000
done
iw phy phy1 set netns "$peer" || fail wifi-move
sta ip link set wlan1 up || fail wifi-station
if ip link show wlan1 >/dev/null 2>&1 || sta ip link show wlan0 >/dev/null 2>&1; then
    fail wifi-isolation
fi
echo KML_WIFI_ISOLATED
hostapd /ap.conf >/ap.log 2>&1 &
ap_pid=$!
tries=0
while ! grep -q AP-ENABLED /ap.log; do
    tries=$((tries + 1))
    if ! kill -0 "$ap_pid" 2>/dev/null || [ "$tries" -ge 100 ]; then
        cat /ap.log
        fail wifi-ap
    fi
    usleep 100000
done
ip addr add 192.0.2.1/24 dev wlan0 || fail wifi-ap-address
if [ ! -f /wifi-no-dhcp ]; then
    udhcpd -f -a 100 /dhcp.conf &
    dhcp_pid=$!
fi
echo KML_WIFI_AP
bssid=$(cat /sys/class/net/wlan0/address) || fail wifi-bssid
sta timeout 15 iw dev wlan1 scan freq 2412 > /scan || fail wifi-scan
grep -Fq "BSS $bssid" /scan && grep -q 'SSID: KmodLab$' /scan || fail wifi-ssid
echo KML_WIFI_SCAN
sta timeout 15 iw dev wlan1 connect -w KmodLab 2412 "$bssid" || fail wifi-association
sta iw dev wlan1 link > /link || fail wifi-link
grep -Fq "Connected to $bssid" /link && grep -q 'SSID: KmodLab$' /link || fail wifi-association
echo KML_WIFI_ASSOCIATED
sta udhcpc -i wlan1 -s /lease.sh -n -q -t 4 -T 2 || fail wifi-dhcp
[ -f /lease-ok ] || fail wifi-lease
echo KML_WIFI_DHCP
sta ip route get 192.0.2.1 | grep -q 'dev wlan1' || fail wifi-route
sta ping -I wlan1 -c 3 -s 1472 -w 10 192.0.2.1 >/ping.log || { cat /ping.log; fail wifi-ping; }
cat /ping.log
grep -q '^3 packets transmitted, 3 packets received, 0% packet loss' /ping.log || fail wifi-ping
echo KML_WIFI_PING
sta iw dev wlan1 disconnect || fail wifi-disconnect
sta iw dev wlan1 link | grep -q 'Not connected' || fail wifi-still-connected
echo KML_WIFI_DISCONNECTED
if [ -n "$dhcp_pid" ]; then kill "$dhcp_pid"; fi
kill "$ap_pid" "$peer"
