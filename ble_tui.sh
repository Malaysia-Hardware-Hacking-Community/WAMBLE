#!/usr/bin/env bash
#
# ble_tui.sh — orchestrator TUI for the WAMBLE toolkit and BLE-Exploits PoCs.
#
# A clean, keyboard-driven terminal UI (arrow keys / j,k / Enter / q) in the
# spirit of a Ratatui app: bordered panels, a highlighted selection, nested
# menus. It just launches the existing Python tools — no Bluetooth logic lives
# here. Authorized/educational use only; the exploit PoCs are for devices you
# own or have written permission to test.
#
# Usage:  ./ble_tui.sh
#
# When the Python package is importable this launcher hands off to
# ``python -m wamble.tui``, the cross-platform rich TUI. The rest of this file
# remains a fallback (set WAMBLE_TUI_FALLBACK=1 to force it).
#
set -uo pipefail

# --- paths -----------------------------------------------------------------
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$HERE/src"
# Make the wamble package importable for `python -m wamble.*`, whether or not the
# project has been pip-installed. (An editable install points here anyway.)
export PYTHONPATH="$SRC${PYTHONPATH:+:$PYTHONPATH}"
# Scan results are saved inside the project (scans/) rather than a hidden temp
# dir, so they are easy to find, reuse across runs, and clear from the TUI. The
# device picker reads the most recent scan; "Delete saved scans" empties the dir.
SCANS_DIR="$HERE/scans"
mkdir -p "$SCANS_DIR" 2>/dev/null || true
SCAN_SECONDS=8   # default scan duration for the picker

if [[ -x "$HERE/.venv/bin/python" ]]; then
  PY="$HERE/.venv/bin/python"
elif [[ -x "$HERE/.venv/Scripts/python.exe" ]]; then
  # Git Bash on Windows: the venv interpreter lives under Scripts/, not bin/.
  PY="$HERE/.venv/Scripts/python.exe"
else
  PY="python3"
fi
CAPTURES="$("$PY" -c 'from wamble.common import captures_path; print(captures_path())' 2>/dev/null || echo "$SRC/wamble/exploits/captures")"

# Prefer the single-source Python TUI so macOS, Git Bash and Linux share one
# implementation. Existing ``./ble_tui.sh`` invocations keep working.
if [[ "${BASH_SOURCE[0]}" == "${0}" && "${WAMBLE_TUI_FALLBACK:-}" != "1" ]]; then
  if "$PY" -c 'import wamble.tui' >/dev/null 2>&1; then
    exec "$PY" -m wamble.tui "$@"
  fi
fi

# --- style -----------------------------------------------------------------
if [[ -t 1 ]]; then
  RESET=$'\033[0m'; BOLD=$'\033[1m'; DIM=$'\033[2m'
  CYAN=$'\033[36m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'
  RED=$'\033[31m'; MAGENTA=$'\033[35m'; BLUE=$'\033[34m'
  HL=$'\033[1;30;46m'   # bold black on cyan — the selected row
  EL=$'\033[K'          # erase to end of line (kills leftovers without a full clear)
else
  RESET=''; BOLD=''; DIM=''; CYAN=''; GREEN=''; YELLOW=''; RED=''; MAGENTA=''; BLUE=''; HL=''; EL=''
fi
# Single source of truth: read the package version so this launcher never drifts
# from pyproject.toml / src/wamble/__init__.py. PY and PYTHONPATH are set above,
# so this works whether or not the project has been pip-installed.
VERSION="$("$PY" -c 'import wamble; print(wamble.__version__)' 2>/dev/null || echo '?')"
MIN_W=40   # narrowest the panel is allowed to get
MAX_W=72   # widest it will grow, so lines stay readable on a big terminal
# Layout globals recomputed each frame by compute_layout, so the UI follows a
# terminal resize: COLS/LINES_ hold the terminal size, W the panel width, PAD
# the left margin that centers the panel, and COMPACT/BANNER_H the banner size.
COLS=80; LINES_=24; W=$MAX_W; PAD=''; COMPACT=0; BANNER_H=9

cleanup(){ printf '\033[?25h%s' "$RESET"; }   # show cursor, reset colour (saved scans persist in scans/)
trap cleanup EXIT INT TERM

clear_screen(){ printf '\033[H\033[2J'; }
home(){ printf '\033[H'; }            # cursor home, no erase — the basis of flicker-free redraw
clear_below(){ printf '\033[J'; }     # erase from cursor to end of screen
hide_cursor(){ printf '\033[?25l'; }
show_cursor(){ printf '\033[?25h'; }

# Visible terminal rows, read from the controlling tty so it is correct even
# when stdout is redirected (as in the device picker's `menu >/dev/tty`).
term_lines(){
  local sz; sz=$(stty size </dev/tty 2>/dev/null) || sz=""
  sz=${sz%% *}
  [[ $sz =~ ^[0-9]+$ ]] && printf '%s' "$sz" || printf '24'
}

# Visible terminal columns, read from the controlling tty like term_lines.
term_cols(){
  local sz; sz=$(stty size </dev/tty 2>/dev/null) || sz=""
  sz=${sz##* }
  [[ $sz =~ ^[0-9]+$ ]] && printf '%s' "$sz" || printf '80'
}

# Recompute the responsive layout from the current terminal size. Called at the
# top of every menu frame and by banner_body, so panel width, centering and
# banner height all track a live resize.
compute_layout(){
  COLS=$(term_cols); LINES_=$(term_lines)
  W=$MAX_W
  (( W > COLS - 2 )) && W=$(( COLS - 2 ))
  (( W < MIN_W ))    && W=$MIN_W
  (( W > COLS ))     && W=$COLS          # pathologically narrow terminal
  local lp=$(( (COLS - W) / 2 )); (( lp < 0 )) && lp=0
  PAD=$(repeat "$lp" ' ')
  # Drop the wombat on a short or narrow terminal so the list keeps its room.
  if (( LINES_ >= 20 && COLS >= 24 )); then COMPACT=0; BANNER_H=9; else COMPACT=1; BANNER_H=2; fi
}

repeat(){ local n=$1 c=$2 out=''; while (( n-- > 0 )); do out+="$c"; done; printf '%s' "$out"; }

# Each primitive ends its line with $EL so a redraw overwrites in place and
# wipes any trailing characters, instead of blanking the whole screen first.
top(){    printf '%s%s╭%s╮%s'"$EL"'\n' "$PAD" "$CYAN" "$(repeat $((W-2)) '─')" "$RESET"; }
bottom(){ printf '%s%s╰%s╯%s'"$EL"'\n' "$PAD" "$CYAN" "$(repeat $((W-2)) '─')" "$RESET"; }
mid(){    printf '%s%s├%s┤%s'"$EL"'\n' "$PAD" "$CYAN" "$(repeat $((W-2)) '─')" "$RESET"; }

# row CONTENT [selected]  — full-width line inside the panel, PAD-centered.
# Content longer than the panel is truncated so it never breaks the border.
row(){
  local s=" $1" sel="${2:-0}" max=$((W-2)) pad
  (( ${#s} > max )) && s="${s:0:max}"
  pad=$(( max - ${#s} )); (( pad<0 )) && pad=0
  if [[ "$sel" == 1 ]]; then
    printf '%s%s│%s%s%s%s│%s'"$EL"'\n' "$PAD" "$CYAN" "$RESET$HL" "$s$(repeat $pad ' ')" "$RESET" "$CYAN" "$RESET"
  else
    printf '%s%s│%s%s%s│%s'"$EL"'\n' "$PAD" "$CYAN" "$RESET" "$s$(repeat $pad ' ')" "$CYAN" "$RESET"
  fi
}
title_row(){
  local s=" $1" max=$((W-2)) pad
  (( ${#s} > max )) && s="${s:0:max}"
  pad=$(( max - ${#s} )); (( pad<0 )) && pad=0
  printf '%s%s│%s%s%s%s│%s'"$EL"'\n' "$PAD" "$CYAN" "$BOLD$MAGENTA" "$s$(repeat $pad ' ')" "$RESET" "$CYAN" "$RESET"
}

# cline TEXT [COLOR] — print TEXT centered across the whole terminal width, with
# $EL so a redraw overwrites cleanly. Used for the banner's single-line rows.
cline(){
  local text="$1" color="${2:-}" lp
  lp=$(( (COLS - ${#text}) / 2 )); (( lp < 0 )) && lp=0
  printf '%s%s%s%s'"$EL"'\n' "$(repeat "$lp" ' ')" "$color" "$text" "$RESET"
}

# banner_body draws without clearing (for flicker-free redraw); banner clears
# first, for one-shot screens (run output, prompts). It recomputes the layout so
# a direct caller (banner/run) centers correctly too, and shows the wombat only
# when the terminal is big enough, falling back to a one-line banner otherwise.
banner_body(){
  compute_layout
  if (( COMPACT )); then
    cline "WAMBLE v$VERSION  Windows And Mac BLE" "$BOLD$CYAN"
    printf '%s'"$EL"'\n'
    return
  fi
  # The wombat mascot, centered as a block so its shape is preserved. Drawn
  # squat and broad with a big nose and small rounded ears, the way a wombat is.
  local art=('   __      __   ' '  /  \____/  \  ' ' / o        o \ ' '(     (__)     )' ' \            / ' "  '-||----||-'  ")
  local art_w=16 line alp ap
  alp=$(( (COLS - art_w) / 2 )); (( alp < 0 )) && alp=0
  ap=$(repeat "$alp" ' ')
  for line in "${art[@]}"; do
    printf '%s%s%s%s'"$EL"'\n' "$ap" "$CYAN" "$line" "$RESET"
  done
  cline "WAMBLE  v$VERSION" "$BOLD$CYAN"
  cline "Windows And Mac BLE toolkit & PoCs" "$DIM"
  printf '%s'"$EL"'\n'
}
banner(){ clear_screen; banner_body; }
footer(){ printf '%s'"$EL"'\n%s %s%s%s'"$EL"'\n' '' "$PAD" "$DIM" "$1" "$RESET"; }

# --- menu engine -----------------------------------------------------------
# menu "Title" item1 item2 ...   -> sets REPLY_INDEX (-1 on q/back)
REPLY_INDEX=-1
menu(){
  local title="$1"; shift
  local opts=("$@") n=$# sel=0 top0=0 key k2 i win avail H last_size=""
  hide_cursor
  clear_screen            # one clean slate on entry; every frame after redraws in place
  while true; do
    # Fit the list to the terminal: show a scrolling window of `win` rows around
    # the selection rather than letting a long list overflow and scroll.
    compute_layout; H=$LINES_
    # Full clear on a resize so no stale wider/taller frame is left behind.
    if [[ "${COLS}x${LINES_}" != "$last_size" ]]; then clear_screen; last_size="${COLS}x${LINES_}"; fi
    # chrome below the banner: top/title/mid(3)+bottom(1)+footer(2)+2 scroll hints
    avail=$(( H - BANNER_H - 8 ))
    (( avail < 3 )) && avail=3
    win=$n; (( win > avail )) && win=$avail
    (( sel < top0 )) && top0=$sel
    (( sel >= top0 + win )) && top0=$(( sel - win + 1 ))
    (( top0 > n - win )) && top0=$(( n - win ))
    (( top0 < 0 )) && top0=0

    home; banner_body
    top; title_row "$title"; mid
    (( top0 > 0 )) && row "  ▲ $top0 more above" 0
    for (( i = top0; i < top0 + win; i++ )); do
      if (( i == sel )); then row "► ${opts[$i]}" 1; else row "  ${opts[$i]}" 0; fi
    done
    (( top0 + win < n )) && row "  ▼ $(( n - top0 - win )) more below" 0
    bottom
    footer "↑/↓ or j/k · Enter select · q back"
    clear_below           # wipe anything left from a taller previous screen
    IFS= read -rsn1 key
    case "$key" in
      $'\033') IFS= read -rsn2 -t 0.05 k2
               case "$k2" in '[A') ((sel=(sel-1+n)%n));; '[B') ((sel=(sel+1)%n));; esac;;
      ''|$'\n'|$'\r') REPLY_INDEX=$sel; show_cursor; return 0;;
      k|K) ((sel=(sel-1+n)%n));;
      j|J) ((sel=(sel+1)%n));;
      q|Q) REPLY_INDEX=-1; show_cursor; return 0;;
    esac
  done
}

# --- input + run helpers ---------------------------------------------------
ask(){ # ask "Prompt" [default] -> echoes answer (reads from the terminal)
  local p="$1" d="${2:-}" v
  if [[ -n "$d" ]]; then
    printf '%s %s[%s]%s: ' "$p" "$DIM" "$d" "$RESET" >/dev/tty
    IFS= read -r v </dev/tty; echo "${v:-$d}"
  else
    printf '%s: ' "$p" >/dev/tty; IFS= read -r v </dev/tty; echo "$v"
  fi
}
confirm(){ local a; a="$(ask "$1 (y/N)")"; [[ "$a" == [yY]* ]]; }

run(){ # run a command, show output, pause
  show_cursor; banner
  printf ' %s▶ %s%s\n\n' "$GREEN" "$*" "$RESET"
  "$@"; local rc=$?
  printf '\n %s[exit %d] Press Enter to return…%s' "$DIM" "$rc" "$RESET"
  IFS= read -r _ </dev/tty
}

# --- device picker ---------------------------------------------------------
# need_device is called as  d="$(need_device)"  so ONLY the chosen identifier
# may reach stdout. Every bit of UI (banner, menu, prompts) is therefore drawn
# to /dev/tty — writing it to stdout would capture the ANSI banner into the
# device name and break the match. Scans are saved in scans/ so one scan feeds
# many actions; "Rescan now" writes a fresh file and the picker reads the latest.

# A new scan gets a timestamped file; the picker reads the most recent one, so a
# fresh scan feeds it while older scans stay available until cleared.
new_scan_file(){ printf '%s/scan-%s.json' "$SCANS_DIR" "$(date +%Y%m%d-%H%M%S)"; }
latest_scan_file(){ ls -1t "$SCANS_DIR"/scan-*.json 2>/dev/null | head -n1; }

run_scan_to_cache(){ # $1 = seconds; progress + table shown on the tty
  local secs="${1:-$SCAN_SECONDS}" out
  out="$(new_scan_file)"
  "$PY" -m wamble.scan -t "$secs" --write-to "$out" >/dev/tty 2>&1
  printf '\n %sPress Enter to choose a device…%s' "$DIM" "$RESET" >/dev/tty
  IFS= read -r _ </dev/tty
}

# Emit "target<TAB>rssi<TAB>name" per cached device, strongest signal first.
# target prefers a saved @alias or a unique advertised name, and falls back to
# the address only when needed (macOS CoreBluetooth UUIDs rotate across reboots).
# The name is resolved fresh on every call: the advertised name wins, otherwise
# an identity a later `wamble-enum` learned for this address or advertised name,
# otherwise the derived vendor/beacon label captured at scan time.
parse_scan_cache(){
  local f; f="$(latest_scan_file)"
  [[ -n $f && -s $f ]] || return 0
  "$PY" - "$f" <<'PYEOF'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)
try:
    from wamble.common import learned_identity, load_targets, preferred_scan_target
except Exception:
    def learned_identity(_addr, _name=""):
        return ""
    def load_targets():
        return {}
    def preferred_scan_target(record, _records, _targets=None):
        return str(record.get("address", "")).strip()
devs = data.get("devices", []) or []
devs.sort(key=lambda d: d.get("rssi") if d.get("rssi") is not None else -999,
          reverse=True)
targets = load_targets()
for d in devs:
    addr = str(d.get("address", "")).strip()
    if not addr:
        continue
    rssi = d.get("rssi")
    # Never emit an empty field: IFS=<tab> in the bash reader collapses runs of
    # tabs, so an empty RSSI would merge columns and misalign the row.
    rssi = "—" if rssi is None else str(rssi)
    advertised = d.get("name") or ""
    if advertised and advertised != "(unnamed)":
        name = advertised
    else:
        name = learned_identity(addr) or d.get("display") or "(unnamed)"
    name = name.replace("\t", " ").replace("\n", " ")
    target = preferred_scan_target(d, devs, targets).replace("\t", " ").replace("\n", " ")
    print(f"{target}\t{rssi}\t{name}")
PYEOF
}

pick_device(){ # echoes a device identifier, or nothing if cancelled
  [[ -n "$(latest_scan_file)" ]] || run_scan_to_cache "$SCAN_SECONDS"
  while true; do
    local addrs=() labels=() addr rssi name lbl
    while IFS=$'\t' read -r addr rssi name; do
      [[ -z $addr ]] && continue
      addrs+=("$addr")
      printf -v lbl '%-28.28s %6s dBm  %s' "$name" "$rssi" "$addr"
      labels+=("$lbl")
    done < <(parse_scan_cache)

    local opts=("↻ Rescan now")
    [[ ${#addrs[@]} -gt 0 ]] && opts+=("${labels[@]}")
    opts+=("⌨  Type a name/address manually")

    menu "Target device — pick from last scan" "${opts[@]}" >/dev/tty
    local idx=$REPLY_INDEX ndev=${#addrs[@]}

    if (( idx < 0 )); then
      return                                   # q/back → cancel
    elif (( idx == 0 )); then
      run_scan_to_cache "$SCAN_SECONDS"; continue
    elif (( idx == ndev + 1 )); then
      ask "Target device (name substring or address)"; return   # manual
    else
      printf '%s\n' "${addrs[idx-1]}"; return   # picked a scanned device
    fi
  done
}

need_device(){ pick_device; }

# --- toolkit actions -------------------------------------------------------
t_scan(){ banner; local s out; s="$(ask 'Scan seconds' '8')"; out="$(new_scan_file)"; run "$PY" -m wamble.scan -t "$s" --write-to "$out"; }
t_watch(){
  banner
  local to; to="$(ask 'Timeout seconds (blank = until Ctrl-C)')"
  if [[ -n $to ]]; then run "$PY" -m wamble.watch --timeout "$to"
  else run "$PY" -m wamble.watch; fi
}
t_enum(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.enum "$d" --readable; }
t_cli(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.interactive "$d"; }
t_find(){ local d u; d="$(need_device)"; [[ -z $d ]] && return; u="$(ask 'UUID substring')"; run "$PY" -m wamble.find "$d" "$u"; }
t_batt(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.battery "$d"; }
t_info(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.device_info "$d"; }
t_mtu(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.mtu "$d"; }
t_params(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.params "$d" --get; }
t_bench(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.bench "$d"; }
t_range(){
  local d to; d="$(need_device)"; [[ -z $d ]] && return
  to="$(ask 'Timeout seconds (blank = until Ctrl-C)')"
  if [[ -n $to ]]; then run "$PY" -m wamble.range "$d" --timeout "$to"
  else run "$PY" -m wamble.range "$d"; fi
}
t_pair(){
  local d c; d="$(need_device)"; [[ -z $d ]] && return
  c="$(ask 'Encrypted char UUID to trigger/verify pairing (blank = none)')"
  if [[ -n $c ]]; then run "$PY" -m wamble.pair "$d" --char "$c"
  else run "$PY" -m wamble.pair "$d"; fi
}
t_export(){
  local d out; d="$(need_device)"; [[ -z $d ]] && return
  out="$(ask 'Output JSON path (blank = stdout)')"
  if [[ -n $out ]]; then run "$PY" -m wamble.export "$d" -o "$out"
  else run "$PY" -m wamble.export "$d"; fi
}
t_export_diff(){
  local old new
  old="$(ask 'Old snapshot JSON')"
  new="$(ask 'New snapshot JSON')"
  [[ -z $old || -z $new ]] && return
  run "$PY" -m wamble.export --diff "$old" "$new"
}
t_batch(){
  local d script; d="$(need_device)"; [[ -z $d ]] && return
  script="$(ask 'Command script path (or - for stdin)')"
  [[ -z $script ]] && return
  run "$PY" -m wamble.batch "$d" "$script"
}
t_profile(){
  local d p to
  d="$(need_device)"; [[ -z $d ]] && return
  p="$(ask 'Profile heart-rate|thermometer|csc (blank = auto)')"
  to="$(ask 'Timeout seconds (blank = until Ctrl-C)')"
  local args=("$PY" -m wamble.profiles "$d")
  [[ -n $p ]] && args+=(-p "$p")
  [[ -n $to ]] && args+=(--timeout "$to")
  run "${args[@]}"
}
t_adv_log(){
  local out to name
  out="$(ask 'CSV output path (blank = stdout)')"
  to="$(ask 'Timeout seconds (blank = until Ctrl-C)')"
  name="$(ask 'Name substring filter (blank = all)')"
  local args=("$PY" -m wamble.adv_log)
  [[ -n $out ]] && args+=(-o "$out")
  [[ -n $to ]] && args+=(--timeout "$to")
  [[ -n $name ]] && args+=(-n "$name")
  run "${args[@]}"
}
t_notify_log(){
  local d out to ch
  d="$(need_device)"; [[ -z $d ]] && return
  out="$(ask 'CSV output path (blank = stdout)')"
  ch="$(ask 'Characteristic UUID/handle (blank = all notify/indicate)')"
  to="$(ask 'Timeout seconds (blank = until Ctrl-C)')"
  local args=("$PY" -m wamble.notify_log "$d")
  [[ -n $out ]] && args+=(-o "$out")
  [[ -n $ch ]] && args+=(-c "$ch")
  [[ -n $to ]] && args+=(--timeout "$to")
  run "${args[@]}"
}
t_analyze(){
  local path out
  path="$(ask 'Log or snapshot file to analyze')"
  [[ -z $path ]] && return
  out="$(ask 'Markdown output path (blank = terminal summary)')"
  if [[ -n $out ]]; then run "$PY" -m wamble.analyze "$path" -o "$out"
  else run "$PY" -m wamble.analyze "$path"; fi
}
t_targets(){
  menu "Saved target aliases (wamble-targets)" \
    "List aliases" \
    "Add / update alias" \
    "Remove alias" \
    "Show profiles file path" \
    "← Back"
  case $REPLY_INDEX in
    0) run "$PY" -m wamble.targets list;;
    1) local name ident
       name="$(ask 'Alias (without @)')"; ident="$(ask 'Name substring or address')"
       [[ -n $name && -n $ident ]] && run "$PY" -m wamble.targets add "$name" "$ident";;
    2) local name; name="$(ask 'Alias to remove')"
       [[ -n $name ]] && run "$PY" -m wamble.targets remove "$name";;
    3) run "$PY" -m wamble.targets path;;
    *) return;;
  esac
}

# Delete the saved scan JSONs from scans/. The device picker rescans on demand,
# so clearing them only drops saved results, never breaks the next pick.
t_clear_scans(){
  banner
  local files=("$SCANS_DIR"/scan-*.json)
  # No nullglob here, so an unmatched glob stays literal: test the first entry.
  if [[ ! -e ${files[0]} ]]; then
    printf ' %sNo saved scans in %s%s\n' "$YELLOW" "$SCANS_DIR" "$RESET"
    IFS= read -r _ </dev/tty; return
  fi
  printf ' %sSaved scans in %s:%s\n' "$BOLD" "$SCANS_DIR" "$RESET"
  local f
  for f in "${files[@]}"; do printf '   %s\n' "$(basename "$f")"; done
  printf '\n'
  if confirm "Delete these ${#files[@]} scan file(s)?"; then
    rm -f "${files[@]}"
    printf ' %sDeleted %s scan file(s).%s\n' "$GREEN" "${#files[@]}" "$RESET"
  else
    printf ' %sCancelled.%s\n' "$DIM" "$RESET"
  fi
  IFS= read -r _ </dev/tty
}

toolkit_menu(){
  while true; do
    menu "BLE Toolkit (gatttool/BlueZ-style, read-oriented)" \
      "Scan advertisements        (wamble-scan)" \
      "Watch advertisements live  (wamble-watch)" \
      "Log advertisements         (wamble-adv-log)" \
      "Enumerate GATT + reads     (wamble-enum)" \
      "Interactive GATT client    (wamble-gatt)" \
      "Batch GATT commands        (wamble-batch)" \
      "Find UUID                  (wamble-find)" \
      "Battery level              (wamble-battery)" \
      "Device information         (wamble-device-info)" \
      "Read SIG profile           (wamble-profile)" \
      "ATT MTU                    (wamble-mtu)" \
      "Connection params (--get)  (wamble-params)" \
      "Export GATT snapshot       (wamble-export)" \
      "Diff GATT snapshots        (wamble-export --diff)" \
      "Connection benchmark       (wamble-bench)" \
      "Signal / range monitor     (wamble-range)" \
      "Log notifications          (wamble-notify-log)" \
      "Pair / unpair              (wamble-pair)" \
      "Manage target aliases      (wamble-targets)" \
      "Analyze logs/snapshots     (wamble-analyze)" \
      "Delete saved scans         (clear scans/)" \
      "← Back"
    case $REPLY_INDEX in
      0) t_scan;; 1) t_watch;; 2) t_adv_log;; 3) t_enum;; 4) t_cli;;
      5) t_batch;; 6) t_find;; 7) t_batt;; 8) t_info;; 9) t_profile;;
      10) t_mtu;; 11) t_params;; 12) t_export;; 13) t_export_diff;;
      14) t_bench;; 15) t_range;; 16) t_notify_log;; 17) t_pair;;
      18) t_targets;; 19) t_analyze;; 20) t_clear_scans;;
      21|-1) return;;
    esac
  done
}

# --- exploit actions (authorized / own-device) -----------------------------
e_recon(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.exploits.recon_dump "$d"; }
e_posture(){ local d; d="$(need_device)"; [[ -z $d ]] && return; run "$PY" -m wamble.exploits.posture_scan "$d"; }
e_notify(){ local d s; d="$(need_device)"; [[ -z $d ]] && return; s="$(ask 'Capture seconds' '12')"; run "$PY" -m wamble.exploits.notify_capture "$d" --duration "$s"; }
e_adv(){ local d s; d="$(need_device)"; [[ -z $d ]] && return; s="$(ask 'Listen seconds' '25')"; run "$PY" -m wamble.exploits.adv_harvest "$d" --timeout "$s"; }
e_led(){
  local d; d="$(need_device)"; [[ -z $d ]] && return
  banner
  if ! confirm "Authorized: do you own '$d' / have permission?"; then
    printf '\n %sNot authorized — aborting.%s\n' "$YELLOW" "$RESET"; IFS= read -r _ </dev/tty; return
  fi
  run "$PY" -m wamble.exploits.led_unauth_control "$d" --authorized --demo
}
e_replay(){
  local d cap; d="$(need_device)"; [[ -z $d ]] && return
  banner
  if ! confirm "Authorized: do you own '$d' / have permission?"; then
    printf '\n %sNot authorized — aborting.%s\n' "$YELLOW" "$RESET"; IFS= read -r _ </dev/tty; return
  fi
  cap="$(ask 'Capture file to replay (path under captures/)')"
  [[ -z $cap ]] && return
  [[ -f $cap ]] || cap="$CAPTURES/$cap"
  run "$PY" -m wamble.exploits.replay "$d" --authorized --from-capture "$cap"
}
e_deface(){
  local d; d="$(need_device)"; [[ -z $d ]] && return
  banner
  if ! confirm "Authorized: do you own '$d' / have permission?"; then
    printf '\n %sNot authorized — aborting.%s\n' "$YELLOW" "$RESET"; IFS= read -r _ </dev/tty; return
  fi
  menu "Deface $d (Device Name -> PWNED!)" "deface (write PWNED!)" "restore original name" "← Back"
  case $REPLY_INDEX in
    0) run "$PY" -m wamble.exploits.deface "$d" --authorized;;
    1) run "$PY" -m wamble.exploits.deface "$d" --authorized --restore;;
    *) return;;
  esac
}
e_persist(){
  local d phase; d="$(need_device)"; [[ -z $d ]] && return
  banner
  if ! confirm "Authorized: do you own '$d' / have permission?"; then
    printf '\n %sNot authorized — aborting.%s\n' "$YELLOW" "$RESET"; IFS= read -r _ </dev/tty; return
  fi
  menu "Persistence phase for $d" "arm (set state, then power-cycle)" "verify (after reboot)" "← Back"
  case $REPLY_INDEX in
    0) local hex; hex="$(ask 'Value to persist, hex (known-valid!)')"; [[ -z $hex ]] && return
       run "$PY" -m wamble.exploits.persistence_test arm "$d" --authorized --write "$hex";;
    1) run "$PY" -m wamble.exploits.persistence_test verify "$d" --authorized;;
    *) return;;
  esac
}

e_fuzz(){
  local d; d="$(need_device)"; [[ -z $d ]] && return
  banner
  if ! confirm "Authorized: do you own '$d' / have permission?"; then
    printf '\n %sNot authorized — aborting.%s\n' "$YELLOW" "$RESET"; IFS= read -r _ </dev/tty; return
  fi
  menu "Fuzz writable characteristics on $d" \
    "dry run (list payloads, write nothing)" \
    "execute (actually fuzz — can hang the device)" \
    "← Back"
  case $REPLY_INDEX in
    0) run "$PY" -m wamble.exploits.gatt_fuzz "$d";;
    1) run "$PY" -m wamble.exploits.gatt_fuzz "$d" --authorized --execute;;
    *) return;;
  esac
}

exploit_menu(){
  while true; do
    menu "BLE-Exploits  ·  authorized / own-device only" \
      "Unauthenticated GATT harvest   (recon, read-only)" \
      "Security-posture assessment    (posture, read-only)" \
      "Notification capture           (notify, read-only)" \
      "Passive advertisement harvest  (adv, no connection)" \
      "LED control PoC                (led, gated)" \
      "Capture-replay / forgery       (replay, gated)" \
      "Persistence across reboot      (persistence, gated)" \
      "Device-name deface → PWNED!    (deface, gated)" \
      "GATT write fuzzer              (fuzz, gated)" \
      "← Back"
    case $REPLY_INDEX in
      0) e_recon;; 1) e_posture;; 2) e_notify;; 3) e_adv;; 4) e_led;; 5) e_replay;; 6) e_persist;; 7) e_deface;;
      8) e_fuzz;;
      9|-1) return;;
    esac
  done
}

# --- BLE CTF client (gatttool-style handle I/O) ----------------------------
ctf_menu(){
  banner
  local dev; dev="$(need_device)"
  [[ -z $dev ]] && return
  local C=("$PY" -m wamble.ctf -b "$dev")
  while true; do
    menu "BLE CTF client — target: $dev" \
      "Enumerate (handles)" \
      "Score (read 0x002a)" \
      "MTU check (flag 16 reachability)" \
      "Read handle" \
      "Write hex to handle" \
      "Write string to handle" \
      "Submit flag string (0x002c)" \
      "Listen notify/indicate + trigger" \
      "Read-loop (flag 10)" \
      "← Back"
    local h v s c
    case $REPLY_INDEX in
      0) run "${C[@]}" enum;;
      1) run "${C[@]}" score;;
      2) run "${C[@]}" mtu;;
      3) h="$(ask 'Handle (e.g. 0x002e)')"; [[ -n $h ]] && run "${C[@]}" read -a "$h";;
      4) h="$(ask 'Handle')"; v="$(ask 'Hex value (e.g. 41)')"; [[ -n $h && -n $v ]] && run "${C[@]}" write -a "$h" -n "$v";;
      5) h="$(ask 'Handle')"; s="$(ask 'String')"; [[ -n $h ]] && run "${C[@]}" writestr -a "$h" -s "$s";;
      6) s="$(ask 'Flag string')"; [[ -n $s ]] && run "${C[@]}" submit -s "$s";;
      7) h="$(ask 'Handle')"; v="$(ask 'Trigger hex (blank = none)')"
         [[ -z $h ]] && continue
         if [[ -n $v ]]; then run "${C[@]}" listen -a "$h" -n "$v"; else run "${C[@]}" listen -a "$h"; fi;;
      8) h="$(ask 'Handle' '0x003e')"; c="$(ask 'Count' '1001')"; run "${C[@]}" readloop -a "$h" -c "$c";;
      9|-1) return;;
    esac
  done
}

# --- captures viewer -------------------------------------------------------
view_captures(){
  if [[ ! -d "$CAPTURES" ]] || [[ -z "$(ls -A "$CAPTURES" 2>/dev/null)" ]]; then
    banner; printf ' %sNo captures yet.%s\n' "$YELLOW" "$RESET"; IFS= read -r _ </dev/tty; return
  fi
  local files=() f
  while IFS= read -r f; do files+=("$(basename "$f")"); done < <(ls -1t "$CAPTURES"/*.json 2>/dev/null)
  files+=("← Back")
  while true; do
    menu "Evidence captures ($CAPTURES)" "${files[@]}"
    local idx=$REPLY_INDEX
    if [[ $idx -lt 0 || $idx -ge $(( ${#files[@]} - 1 )) ]]; then return; fi
    run "$PY" -m json.tool "$CAPTURES/${files[$idx]}"
  done
}

# --- dependency check ------------------------------------------------------
check_deps(){
  if ! "$PY" -c 'import bleak, rich' >/dev/null 2>&1; then
    banner
    printf ' %sbleak/rich not available to %s%s\n\n' "$RED" "$PY" "$RESET"
    printf ' Create the venv first:\n\n   %scd %s\n   python3 -m venv .venv && source .venv/bin/activate\n   pip install -r requirements.txt%s\n\n' \
      "$DIM" "$HERE" "$RESET"
    printf ' Press Enter to continue anyway, or Ctrl-C to quit… '
    IFS= read -r _ </dev/tty
  fi
}

# --- main ------------------------------------------------------------------
main(){
  check_deps
  while true; do
    menu "Main menu" \
      "BLE Toolkit        — scan, enumerate, read/write" \
      "BLE-Exploits       — authorized vulnerability PoCs" \
      "BLE CTF client     — gatttool-style handle I/O" \
      "View captures      — JSON evidence" \
      "Quit"
    case $REPLY_INDEX in
      0) toolkit_menu;;
      1) exploit_menu;;
      2) ctf_menu;;
      3) view_captures;;
      4|-1) break;;
    esac
  done
  clear_screen
}

# Run the UI only when executed directly; sourcing exposes the functions alone
# (so the picker and menu engine can be driven from a test harness).
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  main
fi
