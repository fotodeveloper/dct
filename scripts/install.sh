#!/bin/sh
set -eu

release_package=''
package=$release_package

# The release builder embeds only the messages needed before Python is available.
bootstrap_language=${LC_ALL:-${LC_MESSAGES:-${LANG:-en}}}
if [ -t 0 ] && [ -x /usr/bin/defaults ]; then
    preferred=$(/usr/bin/defaults read -g AppleLanguages 2>/dev/null | sed -n '2s/[^a-zA-Z]*\([a-zA-Z][a-zA-Z]\).*/\1/p')
    bootstrap_language=${preferred:-$bootstrap_language}
fi
case "$bootstrap_language" in
    # dct-installer-languages
    *) ;;
esac
if [ "${1:-}" = "--from-checkout" ]; then
    if [ -n "$release_package" ]; then
        printf '%s\n' 'Use the script inside your source checkout for --from-checkout.' >&2
        exit 1
    fi
    shift
    source_dir=$(cd "$(dirname "$0")/.." && pwd -P)
    package="$source_dir[mcp,pg]"
fi

request_migration() {
    if [ -d "$1" ] && [ ! -x "$1/bin/dct" ] &&
       [ ! -f "$1/uv-receipt.toml" ] && [ ! -f "$1/pipx_metadata.json" ]; then
        if [ -n "${incomplete:-}" ]; then
            printf '%s\n%s\n' "$incomplete" "$1" >&2
            exit 1
        fi
        printf '%s\n' "Found an incomplete DCT environment at $1." >&2
        printf '%s\n' 'Inspect its contents and check for other DCT installations. If this directory is abandoned, move it to a safe backup location and rerun the installer.' >&2
        exit 1
    fi
    if [ -n "${migrate:-}" ]; then
        printf '%s\n%s\n' "$migrate" "$1" >&2
        exit 1
    fi
    printf '%s\n' "Found an existing DCT installation at $1." >&2
    cat >&2 <<'GUIDANCE'
Upgrade this installation with its original package manager, then rerun setup.
Keep its Python, package source, extras and other installed tools/dependencies.
For a uv-managed tool, inspect its uv-receipt.toml and use uv tool upgrade dctracker
when its recorded requirements include the needed extras and no exact version.
uv keeps a version recorded with ==, so reinstall such a tool without it:
    uv tool install --upgrade --python 3.13 'dctracker[mcp,pg]'
Replace 3.13 with the recorded Python and repeat the other recorded extras,
packages, commands, constraints, overrides, index, source and options. Include mcp
for assistant use and pg for PostgreSQL alongside the original extras. For an editable
installation, update the original checkout and keep its editable source when
refreshing dependencies in the same environment.
GUIDANCE
    exit 1
}

use_existing() {
    visibility=$1
    candidate=$2
    shift 2
    if [ -e "$candidate" ] || [ -L "$candidate" ]; then
        if [ -f "$candidate" ] && [ -x "$candidate" ] &&
           ready=$("$candidate" setup --check-runtime) && [ "$ready" = "DCT setup runtime ready" ]; then
            candidate_bin=$(dirname "$candidate")
            if [ "$visibility" = public ]; then
                case ":$PATH:" in
                    *":$candidate_bin:"*) ;;
                    *) printf '%s\n' "${path_failed:-Add $candidate_bin to your shell PATH for DCT commands and shell hooks.} ($candidate_bin)" >&2 ;;
                esac
                PATH="$candidate_bin:$PATH"
                export PATH
            else
                printf '%s\n' "${restore:-DCT has no public launcher. Restore it with the original package manager so new terminals and shell hooks can find dct.}" >&2
            fi
            printf '%s\n' "${reuse_install:-Using the existing DCT installation at} $candidate" >&2
            exec "$candidate" setup "$@"
        fi
        request_migration "$candidate"
    fi
}

check_tool() {
    tool=$1
    shift
    if [ -d "$tool" ]; then
        use_existing private "$tool/bin/dct" "$@"
        request_migration "$tool"
    fi
}

current=$(command -v dct || :)
if [ -n "$current" ]; then
    use_existing public "$current" "$@"
fi
user_bin=${XDG_BIN_HOME:-$HOME/.local/bin}
use_existing public "${UV_TOOL_BIN_DIR:-$user_bin}/dct" "$@"
use_existing public "${PIPX_BIN_DIR:-$user_bin}/dct" "$@"
if [ -n "${VIRTUAL_ENV:-}" ]; then
    use_existing public "$VIRTUAL_ENV/bin/dct" "$@"
fi
uv_tools=${UV_TOOL_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/uv/tools}
check_tool "$uv_tools/dctracker" "$@"
if [ -n "${PIPX_HOME:-}" ]; then
    check_tool "$PIPX_HOME/venvs/dctracker" "$@"
else
    if command -v pipx >/dev/null 2>&1 && pipx_tools=$(pipx environment --value PIPX_LOCAL_VENVS 2>/dev/null); then
        case "$pipx_tools" in
            /*) check_tool "$pipx_tools/dctracker" "$@" ;;
        esac
    fi
    check_tool "${XDG_DATA_HOME:-$HOME/.local/share}/pipx/venvs/dctracker" "$@"
    check_tool "$HOME/.local/pipx/venvs/dctracker" "$@"
    check_tool "$HOME/Library/Application Support/pipx/venvs/dctracker" "$@"
fi

if [ -z "$package" ]; then
    printf '%s\n' 'Use the install_dct.sh asset from a DCT release, or run the source script with --from-checkout.' >&2
    exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' "${bootstrap:-Installing uv for the current user to manage DCT and Python.}" >&2
    installer=$(curl --fail --silent --show-error --location --proto '=https' https://astral.sh/uv/install.sh)
    install_bin=${UV_INSTALL_DIR:-$user_bin}
    UV_INSTALL_DIR="$install_bin" sh -c "$installer" >&2
    PATH="$install_bin:$PATH"
    export PATH
fi

bin=$(uv tool dir --bin)
use_existing public "$bin/dct" "$@"
tools=$(uv tool dir)
check_tool "$tools/dctracker" "$@"
[ ! -t 0 ] || printf '%s\n' "${preparing:-Preparing DCT and its dependencies...}" >&2
uv tool install --quiet --python 3.13 "$package" >&2
case ":$PATH:" in
    *":$bin:"*) ;;
    *) uv tool update-shell >&2 || printf '%s\n' "${path_failed:-Could not update your shell. Add $bin to PATH for DCT commands and hooks.} ($bin)" >&2 ;;
esac
PATH="$bin:$PATH"
export PATH
exec "$bin/dct" setup "$@"
