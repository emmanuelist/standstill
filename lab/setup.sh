#!/usr/bin/env bash
# Installs virtax on this host and puts Standstill's monitor (built/virtax-vmm) in place. For a disposable host only: it
# changes ssh, the firewall and system services. Follows https://docs.virtax.dev/setup/install/one-server.
set -euo pipefail
trap 'echo "stopped at line $LINENO: $BASH_COMMAND" >&2' ERR
cd "$(dirname "$0")/.."
version=0.1.26 releases=https://storage.googleapis.com/virtax-releases

uname -r; nproc; free -m | sed -n 2p; grep -m1 'model name' /proc/cpuinfo; ls -l /dev/kvm
read -r card addr < <(ip -4 route get 1.1.1.1 | awk '{for(i=1;i<NF;i++){if($i=="dev")d=$(i+1);if($i=="src")s=$(i+1)}} END{if(d)print d,s}')

# The installer works over ssh, here to this same host.
install -d -m 700 ~/.ssh
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys; chmod go-w ~
sudo systemctl start ssh
ssh-keyscan -H "$addr" >> ~/.ssh/known_hosts 2>/dev/null
sudo sysctl -qw net.ipv4.conf.all.rp_filter=2
sudo iptables -I FORWARD -s 10.64.0.0/10 -j ACCEPT
sudo iptables -I FORWARD -d 10.64.0.0/10 -j ACCEPT

for f in SHA256SUMS virtax-install-linux-x86_64; do curl -fsSLO --retry 3 "$releases/releases/$version/$f"; done
grep ' virtax-install-linux-x86_64$' SHA256SUMS | sha256sum -c
chmod +x virtax-install-linux-x86_64
./virtax-install-linux-x86_64 init --example single-node
sed -i -E -e "s/^version = .*/version = \"$version\"/" -e "s/^ssh = .*/ssh = \"$USER@$addr\"/" \
    -e "s/^outside = .*/outside = \"$card\"/" -e "/^#/! s/192\.0\.2\.10/$addr/g" cluster.toml
./virtax-install-linux-x86_64 up cluster.toml
curl -fsSL "$releases/install-vx.sh" | VIRTAX_VERSION=$version sh

sudo systemctl stop virtax-worker
sudo pkill virtax-vmm || true
sudo install -m 755 built/virtax-vmm /usr/local/bin/virtax-vmm
sudo systemctl start virtax-worker

export PATH="$HOME/.local/bin:$PATH"
key=$(cat .virtax-state/api-key)
export VIRTAX_API=$addr VIRTAX_API_KEY=$key
# For a shell of one's own: . .virtax-state/env
printf 'export PATH="$HOME/.local/bin:$PATH" VIRTAX_API=%s VIRTAX_API_KEY=%s\n' "$addr" "$key" > .virtax-state/env
chmod 600 .virtax-state/env
if [ -n "${GITHUB_ENV:-}" ]; then
    echo "::add-mask::$key"
    printf 'VIRTAX_API=%s\nVIRTAX_API_KEY=%s\n' "$addr" "$key" >> "$GITHUB_ENV"
    echo "$HOME/.local/bin" >> "$GITHUB_PATH"
fi
alive=no
for _ in $(seq 60); do
    if vx node list | grep -q 'worker.* alive'; then alive=yes; break; fi
    sleep 1
done
vx node list
[ "$alive" = yes ]
