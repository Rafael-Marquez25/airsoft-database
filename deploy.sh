#!/usr/bin/env bash
set -Eeuo pipefail

usage() {
    cat <<'HELP'
Instala o actualiza Airsoft Database en Raspberry Pi OS.

  ./deploy.sh                       Instalar o actualizar desde este clon.
  ./deploy.sh --port 8091           Cambiar el puerto local de la aplicación.
  ./deploy.sh --set-admin-password  Cambiar la contraseña de Administración.
HELP
}

die() {
    printf 'Error: %s\n' "$*" >&2
    exit 1
}

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
requested_port=
password_only=0
while (($#)); do
    case $1 in
        --help|-h) usage; exit 0 ;;
        --port)
            (($# >= 2)) || die 'Falta el número de puerto.'
            requested_port=$2
            [[ $requested_port =~ ^[1-9][0-9]{0,4}$ ]] && ((requested_port >= 1024 && requested_port <= 65535)) \
                || die 'El puerto debe estar entre 1024 y 65535.'
            shift 2
            ;;
        --set-admin-password) password_only=1; shift ;;
        *) die "Opción desconocida: $1. Consulta ./deploy.sh --help." ;;
    esac
done
[[ $password_only == 0 || -z $requested_port ]] || die 'Usa --set-admin-password por separado.'

if ((EUID != 0)); then
    arguments=()
    [[ -z $requested_port ]] || arguments+=(--port "$requested_port")
    [[ $password_only == 0 ]] || arguments+=(--set-admin-password)
    exec sudo -- "$source_dir/deploy.sh" "${arguments[@]}"
fi

service=airsoft-database
install_dir=/opt/$service
releases=$install_dir/releases
current=$install_dir/current
state_dir=/var/lib/$service
unit_file=/etc/systemd/system/$service.service

exec 9>"/run/lock/$service-deploy.lock"
flock -n 9 || die 'Ya hay un despliegue en curso.'

manage() (
    local code_dir=$1
    shift
    cd -- "$code_dir"
    runuser -u "$service" -- env AIRSOFT_STATE_DIR="$state_dir" /usr/bin/python3 -m airsoft.manage "$@"
)

if [[ $password_only == 1 ]]; then
    [[ -d $current ]] || die 'Instala la aplicación primero con ./deploy.sh.'
    manage "$current" set-admin-password
    printf 'Contraseña actualizada. Las sesiones de Administración anteriores han caducado.\n'
    exit 0
fi

systemctl show --property=Version --value >/dev/null || die 'La instalación requiere systemd en ejecución.'
packages=(python3 python3-flask python3-pil gunicorn curl)
missing=()
for package in "${packages[@]}"; do
    status=$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)
    [[ $status == installed ]] || missing+=("$package")
done
if ((${#missing[@]})); then
    apt-get update
    apt-get install -y -- "${missing[@]}"
fi

if ! getent passwd "$service" >/dev/null; then
    useradd --system --user-group --home-dir "$state_dir" --shell /usr/sbin/nologin "$service"
fi
install -d -m 0755 -- "$releases"
install -d -m 0700 -o "$service" -g "$service" -- "$state_dir" "$state_dir/backups"

previous=
previous_port=
if [[ -L $current ]]; then
    previous=$(readlink -f -- "$current")
    [[ $previous == "$releases"/release-* && -f $previous/service.env ]] || die 'El enlace de la versión actual no es válido.'
    previous_port=$(sed -n 's/^AIRSOFT_PORT=//p' "$previous/service.env")
    [[ -f $state_dir/inventory.sqlite3 ]] || die "Falta la base de datos en $state_dir. Restaura una copia antes de actualizar."
elif [[ -e $current ]]; then
    die "La ruta $current ya existe y debe ser un enlace a la versión instalada."
fi
port=${requested_port:-${previous_port:-8090}}

if [[ $port != "$previous_port" ]] || ! systemctl is-active --quiet "$service.service"; then
    /usr/bin/python3 - "$port" <<'PY' || die 'El puerto local no está disponible. Prueba con ./deploy.sh --port 8091.'
import socket
import sys

with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", int(sys.argv[1])))
PY
fi

release=$(mktemp -d -- "$releases/release-XXXXXXXX")
next_link=$install_dir/.current-$$
cutover=0
complete=0

switch_release() {
    ln -sfn -- "$1" "$next_link"
    mv -Tf -- "$next_link" "$current"
}

wait_for_health() {
    local attempt
    for ((attempt=0; attempt<24; attempt++)); do
        if systemctl is-active --quiet "$service.service" && \
            curl --fail --silent --max-time 1 --noproxy '*' "http://127.0.0.1:$1/healthz" >/dev/null; then
            return 0
        fi
        sleep 0.5
    done
    return 1
}

finish() {
    local result=$?
    trap - EXIT INT TERM
    if ((complete == 0)); then
        set +e
        if ((cutover)); then
            systemctl stop "$service.service"
            if [[ -n $previous ]]; then
                if switch_release "$previous" && install -m 0644 -- "$previous/service.unit" "$unit_file" && \
                    systemctl daemon-reload && systemctl start "$service.service" && wait_for_health "$previous_port"; then
                    printf 'Se ha recuperado la versión anterior. Los datos se conservan.\n' >&2
                else
                    printf 'No se pudo reactivar la versión anterior. Revisa journalctl -u %s.\n' "$service" >&2
                fi
            else
                systemctl disable "$service.service" >/dev/null 2>&1
                rm -f -- "$current" "$unit_file"
                systemctl daemon-reload
                printf 'El servicio no se instaló. Los datos inicializados se conservan en %s.\n' "$state_dir" >&2
            fi
        fi
        if [[ $(readlink -- "$current") != "$release" ]]; then
            rm -rf -- "$release"
        fi
    fi
    rm -f -- "$next_link"
    exit "$result"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

chmod 0755 -- "$release"
cp -R -- "$source_dir/airsoft" "$release/airsoft"
chmod -R u=rwX,go=rX -- "$release/airsoft"
install -m 0644 -- "$source_dir/systemd/$service.service" "$release/service.unit"
printf 'AIRSOFT_PORT=%s\nAIRSOFT_STATE_DIR=%s\nAIRSOFT_SECURE_COOKIES=1\n' "$port" "$state_dir" > "$release/service.env"

schema_version=$(manage "$release" schema-version)
if [[ -n $previous ]]; then
    database_version=$(manage "$release" database-version)
    cutover=1
    systemctl stop "$service.service"
    if ((database_version < schema_version)); then
        backup_file=$state_dir/backups/pre-update-$(date -u +%Y%m%dT%H%M%SZ)-${release##*/}.sqlite3
        manage "$release" backup "$backup_file"
        printf 'Copia de seguridad previa a la migración: %s\n' "$backup_file"
    fi
fi
manage "$release" migrate
if manage "$release" has-admin; then
    :
else
    status=$?
    ((status == 1)) || die 'No se pudo leer la configuración de Administración.'
    manage "$release" set-admin-password
fi

cutover=1
switch_release "$release"
install -m 0644 -- "$release/service.unit" "$unit_file"
systemctl daemon-reload
systemctl enable --now "$service.service"
if ! wait_for_health "$port"; then
    journalctl -u "$service.service" -n 20 --no-pager >&2 || true
    die 'La nueva versión no ha superado la comprobación de salud.'
fi
complete=1
if [[ -n $previous && $previous != "$release" ]]; then
    rm -rf -- "$previous"
fi
printf 'Airsoft Database está operativo en 127.0.0.1:%s. Consulta README.md para habilitar airsoft.home.arpa en tu VPN.\n' "$port"
