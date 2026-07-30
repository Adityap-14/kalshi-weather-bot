#!/usr/bin/env bash
# Arm the MACRO maker probe (variant B) on the Pi — you run this (safety classifier won't
# let the agent arm a real-money loop). Runs the SAME maker_loop.py with MAKER_MARKET=macro
# so it bids FX/rates buckets (EUR/USD, USD/JPY, T-note) instead of weather, tagged
# "loop_macro". Backtested = ~half the adverse selection of weather + ~6x wider spread.
# Same hard caps (1 contract, post_only, <=40c band, never exceeds balance). Offset :10/:40.
#
# CAPITAL WARNING: at ~$1 balance this STARVES against the weather loop — both place ~1 bid
# then wait. For a real B-vs-A comparison either (a) add capital, or (b) instead of running
# both, SWITCH the existing weather loop to macro:
#   sudo systemctl edit purple-maker-loop.service   # add: [Service]\nEnvironment=MAKER_MARKET=macro
# Reversible: TEARDOWN at the end.
set -euo pipefail
: "${PURPLE_PI_HOST:?Set PURPLE_PI_HOST=user@host (your Pi's SSH address) before running this script}"
PI="$PURPLE_PI_HOST"; KEY="${PURPLE_PI_SSH_KEY:-$HOME/.ssh/pi_purple}"; SSH="ssh -i $KEY -o BatchMode=yes $PI"

echo "1/3 install macro service..."
$SSH 'sudo tee /etc/systemd/system/purple-maker-macro.service >/dev/null' <<'EOF'
[Unit]
Description=Purple Salmon maker loop — MACRO variant (FX/rates, tag loop_macro)
[Service]
Type=oneshot
User=aditya
WorkingDirectory=/home/aditya/kalshi-bot-pi
Environment=MAKER_MARKET=macro
EnvironmentFile=-/home/aditya/PurpleSalmon/.kalshi.env
EnvironmentFile=-/home/aditya/PurpleSalmon/.telegram.env
ExecStart=/home/aditya/kalshi-bot-pi/venv/bin/python maker_loop.py
EOF

echo "2/3 install timer (every 30 min at :10/:40, self-gates 18-24 UTC)..."
$SSH 'sudo tee /etc/systemd/system/purple-maker-macro.timer >/dev/null' <<'EOF'
[Unit]
Description=Run the macro maker loop every 30 min (self-gates to 18-24 UTC)
[Timer]
OnCalendar=*:10/30
Persistent=true
[Install]
WantedBy=timers.target
EOF

echo "3/3 enable + start..."
$SSH 'sudo systemctl daemon-reload && sudo systemctl enable --now purple-maker-macro.timer && \
      systemctl list-timers "purple-maker-*" --no-pager'
echo
echo "DONE. drift scoreboard 'by source' table now compares loop (weather) vs loop_macro."
echo "TEARDOWN: ssh -i $KEY $PI 'sudo systemctl disable --now purple-maker-macro.timer; \\"
echo "  sudo rm -f /etc/systemd/system/purple-maker-macro.{service,timer}; sudo systemctl daemon-reload'"
