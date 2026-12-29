#!/usr/bin/env bash
set -euo pipefail

RAW_BASE="https://raw.githubusercontent.com/xuebinxu0724-arch/musk-jensen-daily-news/main/scripts"
BIN_DIR="$HOME/voice-clone/bin"
LOCAL_BIN="$HOME/.local/bin"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/com.xu.hot-news-voice-swap.plist"
LOG_DIR="$HOME/Library/Logs"
LOG_PATH="$LOG_DIR/hot-news-voice-swap.log"

mkdir -p "$BIN_DIR" "$LOCAL_BIN" "$PLIST_DIR" "$LOG_DIR"

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

if [ ! -f "$HOME/voice-clone/ref.wav" ] || [ ! -f "$HOME/voice-clone/ref.txt" ]; then
  echo "ERROR: Missing $HOME/voice-clone/ref.wav or $HOME/voice-clone/ref.txt" >&2
  exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
  echo "0/4 Installing ffmpeg via Homebrew (required for lossless audio remux)..."
  brew install ffmpeg
fi

echo "1/4 Downloading latest Mac M5 voice-swap scripts..."
curl -fsSL "$RAW_BASE/swap_voice_mlx.py" -o "$BIN_DIR/swap_voice_mlx.py"
curl -fsSL "$RAW_BASE/auto_swap_hot_news_mac.py" -o "$BIN_DIR/auto_swap_hot_news_mac.py"
chmod +x "$BIN_DIR/swap_voice_mlx.py" "$BIN_DIR/auto_swap_hot_news_mac.py"

echo "2/4 Installing shortcut commands: swap-hot-news & swap-sv-ai..."
cat > "$LOCAL_BIN/swap-hot-news" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
exec /usr/bin/caffeinate -i /usr/bin/python3 "$HOME/voice-clone/bin/auto_swap_hot_news_mac.py" --open "$@"
EOF
chmod +x "$LOCAL_BIN/swap-hot-news"

cat > "$LOCAL_BIN/swap-sv-ai" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
exec /usr/bin/caffeinate -i /usr/bin/python3 "$HOME/voice-clone/bin/auto_swap_hot_news_mac.py" --only sv-ai --open "$@"
EOF
chmod +x "$LOCAL_BIN/swap-sv-ai"

launchctl bootout "gui/$(id -u)/com.xu.hot-news-voice-swap" 2>/dev/null || true

echo "3/4 Running first voice-swap sync now (hot-news + Silicon Valley AI, live progress + auto preview)..."
"$LOCAL_BIN/swap-hot-news"

echo "4/4 Enabling background macOS LaunchAgent (runs at login + every 30 min)..."
cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.xu.hot-news-voice-swap</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/caffeinate</string>
    <string>-i</string>
    <string>/usr/bin/python3</string>
    <string>${BIN_DIR}/auto_swap_hot_news_mac.py</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${LOCAL_BIN}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HOME</key>
    <string>${HOME}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>StartInterval</key>
  <integer>1800</integer>
  <key>StandardOutPath</key>
  <string>${LOG_PATH}</string>
  <key>StandardErrorPath</key>
  <string>${LOG_PATH}</string>
</dict>
</plist>
EOF

launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"

echo ""
echo "ALL SET! LaunchAgent com.xu.hot-news-voice-swap is active (covers 社会热点新闻 + 硅谷AI前沿每日情报)."
echo "Manual trigger anytime: swap-hot-news (both) or swap-sv-ai (Silicon Valley AI only)"
echo "Log file: $LOG_PATH"
