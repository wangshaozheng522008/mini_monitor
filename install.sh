#!/usr/bin/env bash
set -euo pipefail

uuid='mini-monitor@wangshaozheng522008.github.com'
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/extension" && pwd)
shell_data="${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell"
extensions="$shell_data/extensions"
destination="$extensions/$uuid"

if [[ $# -gt 1 || (${1:-} != '' && ${1:-} != --uninstall) ]]; then
    printf '用法：%s [--uninstall]\n' "$0" >&2
    exit 2
fi

if [[ $EUID -eq 0 ]]; then
    printf '请在 Ubuntu 桌面中以日常登录用户运行，安装过程无需 sudo。\n' >&2
    exit 1
fi

if ! command -v gnome-shell >/dev/null || ! command -v gjs >/dev/null; then
    printf 'Mini Monitor 需要 Ubuntu 的 GNOME 桌面。\n' >&2
    exit 1
fi

update_settings() {
    gjs -c '
        const settings = new imports.gi.Gio.Settings({schema_id: "org.gnome.shell"});
        const [id, action] = ARGV;
        for (const key of ["enabled-extensions", "disabled-extensions"]) {
            const ids = settings.get_strv(key);
            const enableHere = key === "enabled-extensions" && action === "enable";
            if (ids.includes(id) === enableHere)
                continue;
            const next = enableHere ? [...ids, id] : ids.filter(item => item !== id);
            if (!settings.set_strv(key, next))
                throw new Error(`Could not update org.gnome.shell ${key}`);
        }
        imports.gi.Gio.Settings.sync();
    ' "$uuid" "$1"
}

mkdir -p -- "$extensions"
exec 9>"$shell_data/.mini-monitor.lock"
flock 9

if [[ ${1:-} == --uninstall ]]; then
    update_settings remove
    rm -rf -- "$destination"
    printf 'Mini Monitor 已卸载。\n'
    exit 0
fi

if [[ ! -x /usr/bin/python3 ]]; then
    printf '缺少 Python 3。请先运行 sudo apt install python3。\n' >&2
    exit 1
fi

shell_version=$(gnome-shell --version)
read -r _ _ version <<< "$shell_version"
case ${version%%.*} in
    42|43|44) entry=legacy.js; versions='"42", "43", "44"' ;;
    45|46|47|48|49|50) entry=modern.js; versions='"45", "46", "47", "48", "49", "50"' ;;
    *) printf '当前 GNOME 版本不在支持范围内：%s\n' "$shell_version" >&2; exit 1 ;;
esac

stage=$(mktemp -d -- "$shell_data/.mini-monitor.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
mkdir -- "$stage/extension"
cat -- "$source_dir/$entry" "$source_dir/panel.js" > "$stage/extension/extension.js"
cp -R -- "$source_dir/stylesheet.css" "$source_dir/sample.py" "$source_dir/icons" "$stage/extension/"
cat > "$stage/extension/metadata.json" <<EOF
{
  "uuid": "$uuid",
  "name": "Mini Monitor",
  "description": "Live CPU, memory and GPU readings for the GNOME top bar",
  "shell-version": [$versions],
  "version": 2
}
EOF

if [[ -e $destination ]]; then
    mv -T -- "$destination" "$stage/previous"
fi
if ! mv -T -- "$stage/extension" "$destination"; then
    if [[ -d $stage/previous ]]; then
        mv -T -- "$stage/previous" "$destination"
    fi
    exit 1
fi

if ! update_settings enable; then
    printf '扩展文件已安装。请在 GNOME Extensions 应用中启用 Mini Monitor。\n' >&2
    exit 1
fi

printf 'Mini Monitor 已安装。注销并重新登录后，指标会显示在右上角。\n'
if [[ $(gsettings get org.gnome.shell disable-user-extensions) == true ]]; then
    printf '系统已暂停所有用户扩展，请在 GNOME Extensions 应用中打开扩展总开关。\n'
fi
