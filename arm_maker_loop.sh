#!/usr/bin/env bash
# Arm the capped LIVE maker loop on the Raspberry Pi (you run this; it makes YOU the
# human who armed the unattended real-money loop — the safety classifier won't let the
# agent do this autonomously). Run from git-bash on the Windows box:  bash arm_maker_loop.sh
#
# It: (1) copies the corrected files + your Kalshi key to the Pi, (2) writes a locked
# creds env file, (3) installs two systemd timers — the maker loop (gated 18-24 UTC,
# hard-capped: 1 contract, post-only, <=40c, never exceeds balance) and the read-only
# fill-watcher (Telegram-pings you on fills + logs post-fill drift). Reversible: see TEARDOWN.
set -euo pipefail

: "${PURPLE_PI_HOST:?Set PURPLE_PI_HOST=user@host (your Pi's SSH address) before running this script}"
PI="$PURPLE_PI_HOST"
KEY="${PURPLE_PI_SSH_KEY:-$HOME/.ssh/pi_purple}"
SSH="ssh -i $KEY -o BatchMode=yes $PI"
HERE="$(cd "$(dirname "$0")" && pwd)"

: "${KALSHI_API_KEY_ID:?KALSHI_API_KEY_ID not set in this shell}"
: "${KALSHI_PRIVATE_KEY_PATH:?KALSHI_PRIVATE_KEY_PATH not set in this shell}"
# Windows path (C:\..) -> git-bash path (/c/..) reliably via tr (\134 = backslash)
PEM=$(printf '%s' "$KALSHI_PRIVATE_KEY_PATH" | tr '\134' '/')
if [[ "$PEM" =~ ^([A-Za-z]):(.*)$ ]]; then
  drive=$(printf '%s' "${BASH_REMATCH[1]}" | tr 'A-Z' 'a-z')
  PEM="/${drive}${BASH_REMATCH[2]}"
fi
[ -f "$PEM" ] || { echo "PEM not found at: $PEM"; exit 1; }
echo "using key: $PEM"

echo "1/6  copy corrected code to Pi..."
scp -i "$KEY" "$HERE/paths.py" "$HERE/kalshi_auth.py" "$HERE/maker_loop.py" \
    "$HERE/maker_probe_watch.py" "$PI:~/kalshi-bot-pi/"

echo "2/6  copy Kalshi private key (chmod 600)..."
$SSH 'mkdir -p ~/.kalshi && chmod 700 ~/.kalshi'
scp -i "$KEY" "$PEM" "$PI:~/.kalshi/kalshi-private.pem"
$SSH 'chmod 600 ~/.kalshi/kalshi-private.pem'

echo "3/6  write locked creds env (umask 077; secrets not echoed)..."
$SSH "umask 077; cat > ~/PurpleSalmon/.kalshi.env" <<EOF
KALSHI_API_KEY_ID=$KALSHI_API_KEY_ID
KALSHI_PRIVATE_KEY_PATH=/home/aditya/.kalshi/kalshi-private.pem
PURPLE_SALMON_REPORTS=/home/aditya/PurpleSalmon
EOF
$SSH 'chmod 600 ~/PurpleSalmon/.kalshi.env'

echo "4/6  smoke-test auth from the Pi (read-only balance)..."
$SSH 'set -a; . ~/PurpleSalmon/.kalshi.env; set +a; cd ~/kalshi-bot-pi && \
      ./venv/bin/python -c "from kalshi_auth import KalshiClient; \
      print(\"balance:\", (KalshiClient().get_balance() or {}).get(\"balance\"), \"c\")"'

echo "5/6  install systemd timers (loop + read-only watch)..."
$SSH 'sudo tee /etc/systemd/system/purple-maker-loop.service >/dev/null' <<'EOF'
[Unit]
Description=Purple Salmon maker loop (capped live maker bids)
[Service]
Type=oneshot
User=aditya
WorkingDirectory=/home/aditya/kalshi-bot-pi
EnvironmentFile=-/home/aditya/PurpleSalmon/.kalshi.env
EnvironmentFile=-/home/aditya/PurpleSalmon/.telegram.env
ExecStart=/home/aditya/kalshi-bot-pi/venv/bin/python maker_loop.py
EOF
$SSH 'sudo tee /etc/systemd/system/purple-maker-loop.timer >/dev/null' <<'EOF'
[Unit]
Description=Run maker loop every 30 min (script self-gates to 18-24 UTC)
[Timer]
OnCalendar=*:0/30
Persistent=true
[Install]
WantedBy=timers.target
EOF
$SSH 'sudo tee /etc/systemd/system/purple-maker-watch.service >/dev/null' <<'EOF'
[Unit]
Description=Purple Salmon maker fill-watcher (read-only; Telegram ping on fill)
[Service]
Type=oneshot
User=aditya
WorkingDirectory=/home/aditya/kalshi-bot-pi
EnvironmentFile=-/home/aditya/PurpleSalmon/.kalshi.env
EnvironmentFile=-/home/aditya/PurpleSalmon/.telegram.env
ExecStart=/home/aditya/kalshi-bot-pi/venv/bin/python maker_probe_watch.py
EOF
$SSH 'sudo tee /etc/systemd/system/purple-maker-watch.timer >/dev/null' <<'EOF'
[Unit]
Description=Run maker fill-watcher every 20 min
[Timer]
OnCalendar=*:0/20
Persistent=true
[Install]
WantedBy=timers.target
EOF

echo "6/6  enable + start timers, show status..."
$SSH 'sudo systemctl daemon-reload && \
      sudo systemctl enable --now purple-maker-loop.timer purple-maker-watch.timer && \
      systemctl list-timers "purple-maker-*" --no-pager'

echo
echo "DONE. The loop fires every 30 min and only places bids during 18-24 UTC."
echo "Watch fills:   ssh -i $KEY $PI 'tail ~/PurpleSalmon/maker-probe.jsonl'"
echo "Watch drift:   ssh -i $KEY $PI 'tail ~/PurpleSalmon/maker-probe-drift.jsonl'"
echo
echo "TEARDOWN (stop everything, remove key):"
echo "  ssh -i $KEY $PI 'sudo systemctl disable --now purple-maker-loop.timer purple-maker-watch.timer; \\"
echo "    sudo rm -f /etc/systemd/system/purple-maker-*.{service,timer}; sudo systemctl daemon-reload; \\"
echo "    rm -f ~/.kalshi/kalshi-private.pem ~/PurpleSalmon/.kalshi.env'"
