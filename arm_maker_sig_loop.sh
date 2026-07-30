#!/usr/bin/env bash
# Arm the PARALLEL signal-targeted maker loop on the Pi (you run this — it makes YOU the
# human arming a second unattended real-money loop; the safety classifier won't let the
# agent do it). Run from git-bash:  bash arm_maker_sig_loop.sh
#
# It installs a SECOND systemd timer that runs the SAME maker_loop.py but with
# MAKER_SIGNAL_MODE=1 -> prefers peak/Pavlov buckets, tags orders "loop_sig". The
# original plain loop (purple-maker-loop.timer, tag "loop") is untouched and keeps
# running. The drift scoreboard already splits by source, so this gives a clean
# loop-vs-loop_sig A/B. Same hard caps (1 contract, post_only, <=40c, <=balance).
# Offset 15 min from the plain loop so they don't fire the same instant.
# Reversible: see TEARDOWN at the end.
#
# NOTE ON CAPITAL: with a ~$2 balance the two loops compete for the same cent and will
# mostly alternate (whoever runs first claims it), so this is the STRUCTURE for the A/B,
# not a powered test. Fund more before trusting the loop-vs-loop_sig comparison.
set -euo pipefail
: "${PURPLE_PI_HOST:?Set PURPLE_PI_HOST=user@host (your Pi's SSH address) before running this script}"
PI="$PURPLE_PI_HOST"
KEY="${PURPLE_PI_SSH_KEY:-$HOME/.ssh/pi_purple}"
SSH="ssh -i $KEY -o BatchMode=yes $PI"

echo "1/3  install signal-mode service (MAKER_SIGNAL_MODE=1)..."
$SSH 'sudo tee /etc/systemd/system/purple-maker-loop-sig.service >/dev/null' <<'EOF'
[Unit]
Description=Purple Salmon maker loop — SIGNAL variant (peak/Pavlov-targeted, tag loop_sig)
[Service]
Type=oneshot
User=aditya
WorkingDirectory=/home/aditya/kalshi-bot-pi
Environment=MAKER_SIGNAL_MODE=1
EnvironmentFile=-/home/aditya/PurpleSalmon/.kalshi.env
EnvironmentFile=-/home/aditya/PurpleSalmon/.telegram.env
ExecStart=/home/aditya/kalshi-bot-pi/venv/bin/python maker_loop.py
EOF

echo "2/3  install its timer (every 30 min at :15/:45 — offset from the plain loop)..."
$SSH 'sudo tee /etc/systemd/system/purple-maker-loop-sig.timer >/dev/null' <<'EOF'
[Unit]
Description=Run the signal-variant maker loop every 30 min (self-gates to 18-24 UTC)
[Timer]
OnCalendar=*:15/30
Persistent=true
[Install]
WantedBy=timers.target
EOF

echo "3/3  enable + start, show both loops..."
$SSH 'sudo systemctl daemon-reload && \
      sudo systemctl enable --now purple-maker-loop-sig.timer && \
      systemctl list-timers "purple-maker-loop*" --no-pager'

echo
echo "DONE. Now BOTH run, self-gated to the daytime window:"
echo "  purple-maker-loop.timer      -> plain (cheapest)      tag 'loop'"
echo "  purple-maker-loop-sig.timer  -> peak/Pavlov-targeted  tag 'loop_sig'"
echo "Compare them:  ssh -i $KEY $PI 'cat ~/PurpleSalmon/maker-drift-scoreboard.md'  (see the By source table)"
echo
echo "TEARDOWN (remove ONLY the signal variant, leave the plain loop running):"
echo "  ssh -i $KEY $PI 'sudo systemctl disable --now purple-maker-loop-sig.timer; \\"
echo "    sudo rm -f /etc/systemd/system/purple-maker-loop-sig.{service,timer}; sudo systemctl daemon-reload'"
