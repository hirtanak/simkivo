#!/bin/sh
# Run on the Mac Studio:  sudo sh ~/llm-lan/install.sh
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
D=$(cd "$(dirname "$0")" && pwd)
install -o root -g wheel -m 755 "$D/llm-lan"             /usr/local/sbin/llm-lan
install -o root -g wheel -m 644 "$D/local.llm-lan.plist" /Library/LaunchDaemons/local.llm-lan.plist
[ -f /etc/llm-lan.conf ] || install -o root -g wheel -m 644 "$D/llm-lan.conf" /etc/llm-lan.conf
mkdir -p /usr/local/bin
ln -sf /usr/local/sbin/llm-lan /usr/local/bin/llm-lan    # so plain 'sudo llm-lan' works
. /etc/llm-lan.conf
echo "pass in quick inet proto tcp from { $ALLOW } to any port 11434 keep state" \
  | pfctl -a com.apple/910.llm-lan -nf -                  # syntax check only
launchctl bootout system/local.llm-lan 2>/dev/null || true
launchctl bootstrap system /Library/LaunchDaemons/local.llm-lan.plist
echo; /usr/local/sbin/llm-lan status
