#!/bin/sh
# Create a dedicated dev key (no passphrase, dev clusters only) and publish its public half.
set -e
KEY="$HOME/.ssh/simkivo_dev"
D=$(cd "$(dirname "$0")" && pwd)
[ -f "$KEY" ] || ssh-keygen -t ed25519 -N "" -C "simkivo-dev" -f "$KEY"
mkdir -p "$D/keys"
cp "$KEY.pub" "$D/keys/authorized_keys"
echo "public key -> $D/keys/authorized_keys"
