#!/bin/sh
# Heliopause one-command installer.
# POSIX sh only. No sudo, no shell rc edits, no curl/zip, no telemetry.
set -eu

VERSION=v1.0.0

PREFIX="${HELIOPAUSE_PREFIX:-$HOME/.local/share/heliopause}"
BIN="${HELIOPAUSE_BIN:-$HOME/.local/bin}"
SOURCE="https://github.com/coco-research/heliopause"

usage() {
  printf 'Usage: install.sh [--prefix DIR] [--bin DIR] [--from PATH_OR_URL] [--help]\n'
  printf '\nInstalls Heliopause %s into DIR/%s and writes heliopause + atlas launchers.\n' "$VERSION" "$VERSION"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --prefix)
      [ "$#" -ge 2 ] || { printf 'install.sh: --prefix requires a directory\n' >&2; exit 2; }
      PREFIX=$2
      shift 2
      ;;
    --bin)
      [ "$#" -ge 2 ] || { printf 'install.sh: --bin requires a directory\n' >&2; exit 2; }
      BIN=$2
      shift 2
      ;;
    --from)
      [ "$#" -ge 2 ] || { printf 'install.sh: --from requires a path or URL\n' >&2; exit 2; }
      SOURCE=$2
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      printf 'install.sh: unknown option: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

nl='
'
case "$PREFIX$BIN$SOURCE" in
  *"$nl"*)
    printf 'install.sh: path arguments may not contain newlines\n' >&2
    exit 2
    ;;
esac

clt_fail() {
  printf 'Checking %s ... not found. Run xcode-select --install, wait for it to finish, then run the same command again. Nothing was installed.\n' "$1" >&2
  exit 1
}

git_version_token() {
  # shellcheck disable=SC2086
  set -- $1
  if [ "${3:-}" != "" ]; then
    printf '%s' "$3"
  else
    printf 'ok'
  fi
}

HOME_CLEAN=${HOME%/}

show_path() {
  case "$1" in
    "$HOME_CLEAN"/*) printf '%s/%s' '~' "${1#"$HOME_CLEAN"/}" ;;
    "$HOME_CLEAN") printf '~' ;;
    *) printf '%s' "$1" ;;
  esac
}

sh_quote() {
  _sq_in=$1
  _sq_out="'"
  while :; do
    case "$_sq_in" in
      *"'"*)
        _sq_out="${_sq_out}${_sq_in%%\'*}'\\''"
        _sq_in="${_sq_in#*\'}"
        ;;
      *)
        _sq_out="${_sq_out}${_sq_in}'"
        break
        ;;
    esac
  done
  printf '%s' "$_sq_out"
}

has_marker() {
  while IFS= read -r _hm_line || [ -n "$_hm_line" ]; do
    if [ "$_hm_line" = "# heliopause-launcher" ]; then
      return 0
    fi
  done < "$1"
  return 1
}

check_launcher() {
  if [ -L "$1" ]; then
    printf "%s exists and isn't ours; nothing changed.\n" "$1" >&2
    exit 1
  fi
  if [ -e "$1" ]; then
    if [ ! -f "$1" ] || ! has_marker "$1"; then
      printf "%s exists and isn't ours; nothing changed.\n" "$1" >&2
      exit 1
    fi
  fi
}

printf 'Heliopause by Coco Research · installer for %s\n' "$VERSION"

if ! command -v python3 >/dev/null 2>&1; then
  clt_fail python3
fi
py_ver=$(python3 -B -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>&1) || clt_fail python3
case "$py_ver" in
  *xcode-select*) clt_fail python3 ;;
esac
py_ver=$(printf '%s\n' "$py_ver" | grep -E '^[0-9]+\.[0-9]+(\.[0-9]+)?$' | sed -n '1p')
py_maj=${py_ver%%.*}
py_rest=${py_ver#*.}
if [ "$py_rest" = "$py_ver" ]; then
  clt_fail python3
fi
py_min=${py_rest%%.*}
case "$py_maj" in ''|*[!0-9]*) clt_fail python3 ;; esac
case "$py_min" in ''|*[!0-9]*) clt_fail python3 ;; esac
if [ "$py_maj" -lt 3 ] || { [ "$py_maj" -eq 3 ] && [ "$py_min" -lt 9 ]; }; then
  printf 'python3 %s.%s found; Heliopause needs 3.9 or newer.\n' "$py_maj" "$py_min" >&2
  exit 1
fi
printf 'Checking python3 ............ %s ok\n' "$py_ver"

if ! command -v git >/dev/null 2>&1; then
  clt_fail git
fi
git_out=$(git --version 2>&1) || clt_fail git
case "$git_out" in
  *xcode-select*) clt_fail git ;;
esac
printf 'Checking git ................ %s ok\n' "$(git_version_token "$git_out")"

PREFIX=$(python3 -B -c 'import os, sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$PREFIX")
BIN=$(python3 -B -c 'import os, sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$BIN")
DEST="$PREFIX/$VERSION"

check_launcher "$BIN/heliopause"
check_launcher "$BIN/atlas"

NEED_CLONE=1
if [ -L "$DEST" ]; then
  printf "%s exists and isn't ours; nothing changed.\n" "$DEST" >&2
  exit 1
elif [ -d "$DEST" ]; then
  cur_tag=$(git -C "$DEST" describe --tags 2>/dev/null || true)
  if [ "$cur_tag" = "$VERSION" ]; then
    NEED_CLONE=0
  else
    printf '%s exists and is not %s; nothing changed.\n' "$DEST" "$VERSION" >&2
    exit 1
  fi
elif [ -e "$DEST" ]; then
  printf "%s exists and isn't ours; nothing changed.\n" "$DEST" >&2
  exit 1
fi

SHOWN_DEST=$(show_path "$DEST")
if [ "$NEED_CLONE" -eq 1 ]; then
  mkdir -p "$PREFIX"
  git -c advice.detachedHead=false clone --quiet --branch "$VERSION" --depth 1 -- "$SOURCE" "$DEST"
  printf 'Cloning %s into %s ok\n' "$VERSION" "$SHOWN_DEST"
  printf 'Checked out tag %s ok\n' "$VERSION"
else
  printf 'Already have %s in %s ok\n' "$VERSION" "$SHOWN_DEST"
fi

QUOTED_DEST=$(sh_quote "$DEST")
LINE3="PYTHONPATH=$QUOTED_DEST exec python3 -B -m heliopause \"\$@\""

write_launcher() {
  _wl_target=$1
  if [ -f "$_wl_target" ] && [ ! -L "$_wl_target" ] && [ -x "$_wl_target" ]; then
    _wl_same=0
    _wl_extra=""
    {
      if IFS= read -r _wl_l1 && IFS= read -r _wl_l2 && IFS= read -r _wl_l3 && ! IFS= read -r _wl_extra && [ -z "$_wl_extra" ]; then
        if [ "$_wl_l1" = "#!/bin/sh" ] && [ "$_wl_l2" = "# heliopause-launcher" ] && [ "$_wl_l3" = "$LINE3" ]; then
          _wl_same=1
        fi
      fi
    } < "$_wl_target"
    if [ "$_wl_same" -eq 1 ]; then
      return 0
    fi
  fi
  mkdir -p "$BIN"
  printf '#!/bin/sh\n# heliopause-launcher\n%s\n' "$LINE3" > "$_wl_target"
  python3 -B -c 'import os, sys; os.chmod(sys.argv[1], 0o755)' "$_wl_target"
}

write_launcher "$BIN/heliopause"
write_launcher "$BIN/atlas"

SHOWN_BIN=$(show_path "$BIN")
printf 'Wrote %s/heliopause and %s/atlas\n' "$SHOWN_BIN" "$SHOWN_BIN"
printf 'Installed. Nothing else on this machine was changed.\n'
printf '\nNext: heliopause up   then open http://127.0.0.1:4300\n'
case ":${PATH:-}:" in
  *":$BIN:"*) ;;
  *)
    if [ "$BIN" = "$HOME_CLEAN/.local/bin" ]; then
      printf '%s is not on your PATH. Add it with:  export PATH="$HOME/.local/bin:$PATH"\n' "$SHOWN_BIN"
    else
      printf '%s is not on your PATH. Add it with:  export PATH="%s:$PATH"\n' "$SHOWN_BIN" "$BIN"
    fi
    ;;
esac
