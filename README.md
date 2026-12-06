# Airsoft Database

Inventario de airsoft para la Raspberry Pi. Desde el móvil puedes comprobar el
modelo, el color y la última ubicación conocida de lo que tienes antes de comprar.

## Uso

- **Inventario** busca en las réplicas y en el equipamiento de los tres perfiles.
  Escribe parte de un nombre, marca, modelo, color, ubicación, nota o etiqueta.
  Puedes combinar el texto con el filtro de etiqueta.
- **Réplicas** reúne las fichas compartidas. Crea una ficha y después añade sus
  fotos desde la propia ficha. Puedes subir varias, una por envío, en JPEG, PNG o
  WebP, con un máximo de 10 MiB y 32 megapíxeles por foto.
- **Perfiles** abre el inventario de una persona. Dentro de un perfil, el buscador
  muestra su equipamiento. En **Checklists** hay una lista **Antes de salir** y
  otra **Al volver**. Pulsa un paso para marcarlo. **Desmarcar todos** deja lista
  esa checklist para la próxima partida conservando sus pasos y su orden.
- **Administración** protege con contraseña la edición de los nombres de los
  perfiles, las etiquetas y los enlaces útiles. El resto de la web está disponible
  para los dispositivos que pueden entrar por la VPN, incluida la edición del inventario.

## Instalación en la Raspberry Pi

Requisitos: Raspberry Pi OS Bookworm o Trixie con systemd, acceso a `sudo` y a los
repositorios APT para instalar las dependencias la primera vez. Sustituye
`URL_DEL_REPOSITORIO` por la URL de tu repositorio.

```bash
git clone 'URL_DEL_REPOSITORIO' airsoft-database
cd airsoft-database
./deploy.sh
```

El instalador pedirá una contraseña de Administración de 12 a 256 caracteres en
la primera ejecución. Habilitará el servicio `airsoft-database` para que arranque
con la Pi y verificará que responde en el puerto local `8090`.

```bash
curl --fail http://127.0.0.1:8090/healthz
sudo systemctl status airsoft-database
```

El servidor de aplicación escucha en `127.0.0.1`. Para usar la web en el móvil,
configura el dominio HTTPS de la siguiente sección. Si el puerto está ocupado,
ejecuta `./deploy.sh --port 8091` y usa el mismo puerto en `proxy_pass` y en las
comprobaciones locales. El instalador conserva el puerto elegido en las siguientes
actualizaciones.

## DNS y proxy inverso por WireGuard

Esta configuración añade `airsoft.home.arpa` a los servicios Dnsmasq y Nginx de
la Pi. El ejemplo usa `wg0`, IP `10.42.0.1` y red `10.42.0.0/24`, igual que la
guía del panel de Minecraft. Comprueba los valores de tu Pi antes de aplicarlo.

```bash
ip -4 address show dev wg0
sudo ss -lntup
```

### 1. Añadir el nombre en Dnsmasq

Añade esta línea a `/etc/dnsmasq.d/home-server.conf`, junto a los registros que
ya uses. Ajusta la IP a la de la Pi dentro de WireGuard.

```ini
host-record=airsoft.home.arpa,10.42.0.1
```

```bash
sudo dnsmasq --test && sudo systemctl restart dnsmasq
```

El perfil WireGuard del cliente debe resolver este dominio con Dnsmasq. Si el
cliente aún usa otro DNS con la VPN activa, configura `DNS = 10.42.0.1` en su
perfil. Con un cliente Linux conectado, comprueba el resultado:

```bash
getent ahostsv4 airsoft.home.arpa
```

### 2. Firmar el certificado de `airsoft.home.arpa`

Si configuraste `mc.home.arpa` con la CA privada del panel de Minecraft, puedes
firmar un certificado nuevo con esa misma CA. Ejecuta estos comandos desde el
usuario de la Pi que tiene acceso a sus claves. Ajusta la ruta al clon real de
Minecraft. La clave de la CA se usará para firmar y la clave del nuevo sitio
quedará en un directorio dedicado de Nginx.

```bash
airsoft_ca_dir="$HOME/minecraft-multi-pc/.local/server/tls"
airsoft_tls_work=$(mktemp -d)

openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 \
  -out "$airsoft_tls_work/airsoft.key"
openssl req -new -x509 -sha256 -days 365 -config /dev/null \
  -key "$airsoft_tls_work/airsoft.key" \
  -CA "$airsoft_ca_dir/ca.pem" -CAkey "$airsoft_ca_dir/ca-key.pem" \
  -subj '/CN=airsoft.home.arpa' \
  -addext 'subjectAltName=DNS:airsoft.home.arpa' \
  -addext 'basicConstraints=critical,CA:FALSE' \
  -addext 'keyUsage=critical,digitalSignature' \
  -addext 'extendedKeyUsage=serverAuth' \
  -out "$airsoft_tls_work/airsoft.pem"
openssl verify -purpose sslserver -verify_hostname airsoft.home.arpa \
  -CAfile "$airsoft_ca_dir/ca.pem" "$airsoft_tls_work/airsoft.pem"
```

Cuando `openssl verify` muestre `OK`, instala los archivos:

```bash
sudo install -d -m 0755 /etc/nginx/airsoft-tls
sudo install -m 0600 "$airsoft_tls_work/airsoft.key" /etc/nginx/airsoft-tls/airsoft.key
sudo install -m 0644 "$airsoft_tls_work/airsoft.pem" "$airsoft_ca_dir/ca.pem" /etc/nginx/airsoft-tls/
rm -r -- "$airsoft_tls_work"
```

Si necesitas una CA nueva, créala primero en un directorio privado y usa esa ruta
como `airsoft_ca_dir` en el bloque de firma. Conserva su clave para futuras
renovaciones.

```bash
airsoft_ca_dir="$HOME/.local/share/airsoft-ca"
install -d -m 0700 "$airsoft_ca_dir"
openssl req -new -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -sha256 \
  -noenc -days 3650 -config /dev/null -subj '/CN=Airsoft Home CA' \
  -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout "$airsoft_ca_dir/ca-key.pem" -out "$airsoft_ca_dir/ca.pem"
chmod 0600 "$airsoft_ca_dir/ca-key.pem"
```

### 3. Activar el sitio en Nginx

Crea `/etc/nginx/sites-available/airsoft.home.arpa`:

```nginx
server {
    listen 10.42.0.1:443 ssl;
    server_name airsoft.home.arpa;

    ssl_certificate     /etc/nginx/airsoft-tls/airsoft.pem;
    ssl_certificate_key /etc/nginx/airsoft-tls/airsoft.key;
    client_max_body_size 12m;

    location / {
        proxy_pass http://127.0.0.1:8090;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $remote_addr;
    }
}
```

Activa el sitio la primera vez y valida la configuración antes de recargar:

```bash
sudo ln -s /etc/nginx/sites-available/airsoft.home.arpa /etc/nginx/sites-enabled/airsoft.home.arpa
sudo nginx -t && sudo systemctl reload nginx
```

Si UFW bloquea HTTPS en WireGuard, permite el puerto desde la subred de la VPN.
Mantén la escucha de Nginx en la IP de WireGuard y usa esa VPN para acceder desde
fuera de casa.

```bash
sudo ufw allow in on wg0 from 10.42.0.0/24 to 10.42.0.1 port 443 proto tcp
```

### 4. Comprobar el acceso y renovar el certificado

Si el cliente todavía no confía en la CA, copia **solo el certificado público**
y añádelo a las autoridades de confianza del sistema o navegador. En iOS, instala
el perfil del certificado y activa su confianza en los ajustes de certificados.

```bash
scp tu_usuario@10.42.0.1:/etc/nginx/airsoft-tls/ca.pem ./airsoft-ca.pem
curl --fail --cacert ./airsoft-ca.pem https://airsoft.home.arpa/healthz
```

Abre <https://airsoft.home.arpa> con WireGuard activo. Prueba también una subida
superior a 1 MiB para comprobar el límite de Nginx. Si la web no responde tras
reiniciar la Pi, comprueba que WireGuard ya tiene la IP esperada y revisa
`sudo journalctl -u nginx -b`. Si el log indica que la IP aún no está disponible
al arrancar y WireGuard está gestionado por `wg-quick@wg0.service`, añade esta
configuración con `sudo systemctl edit nginx` y reinicia Nginx:

```ini
[Unit]
Wants=wg-quick@wg0.service
After=wg-quick@wg0.service
```

Antes de que caduque el certificado, repite el paso de firma con la misma CA y
recarga con `sudo nginx -t && sudo systemctl reload nginx`. Puedes ver la fecha
con `openssl x509 -in /etc/nginx/airsoft-tls/airsoft.pem -noout -enddate`.

## Actualización y mantenimiento

Desde el mismo clon, o uno nuevo del repositorio, ejecuta:

```bash
git pull
./deploy.sh
```

El servicio usa una copia del código en `/opt/airsoft-database`. El inventario,
las fotos, las checklists y la configuración de Administración están en
`/var/lib/airsoft-database/inventory.sqlite3`. Si la actualización contiene una
migración, el instalador guarda una copia de la base en el subdirectorio `backups`
antes de aplicarla. Si falla el arranque de una actualización, el instalador
restaura la versión anterior del código y conserva la base de datos. Las
migraciones deben ser compatibles con la versión anterior para ese retorno.

```bash
./deploy.sh --set-admin-password
sudo journalctl -u airsoft-database -n 50 --no-pager
sudo journalctl -u airsoft-database -f
```

### Copia manual

El comando de copia usa la API de respaldo de SQLite y se puede ejecutar
mientras usas la web. Cada nombre de archivo debe ser nuevo.

```bash
cd /opt/airsoft-database/current
airsoft_backup="/var/lib/airsoft-database/backups/manual-$(date -u +%Y%m%dT%H%M%SZ).sqlite3"
sudo -u airsoft-database env AIRSOFT_STATE_DIR=/var/lib/airsoft-database \
  /usr/bin/python3 -m airsoft.manage backup "$airsoft_backup"
```

Guarda una copia fuera de la Pi. Contiene las fotos, la configuración, el hash
de la contraseña y la clave de sesión, así que debe viajar y guardarse de forma
privada. La configuración de Nginx y Dnsmasq y los certificados se respaldan por
separado.

### Restaurar una copia

Elige una copia de confianza que quieras volver a usar. Primero detén el servicio
y sigue el paso anterior de copia manual para conservar el estado actual. Si la
base actual falta o está dañada, conserva sus archivos aparte antes de sustituirla.

```bash
sudo systemctl stop airsoft-database

airsoft_state=/var/lib/airsoft-database
sudo install -o airsoft-database -g airsoft-database -m 0600 \
  /ruta/a/la/copia.sqlite3 "$airsoft_state/restore.sqlite3"
sudo rm -f -- "$airsoft_state/inventory.sqlite3-wal" "$airsoft_state/inventory.sqlite3-shm"
sudo mv -T -- "$airsoft_state/restore.sqlite3" "$airsoft_state/inventory.sqlite3"
```

Desde el clon, vuelve a ejecutar `./deploy.sh` para aplicar las migraciones
pendientes y arrancar. Comprueba las fichas, las fotos y los perfiles desde el
navegador. La contraseña recuperada será la que estaba configurada al crear la
copia. Puedes cambiarla con `./deploy.sh --set-admin-password`.

## Desarrollo local

Con Flask y Pillow instalados en Python, ejecuta desde el repositorio:

```bash
python3 -m airsoft.manage migrate
python3 -m airsoft.manage set-admin-password
python3 -m flask --app airsoft run
python3 -m unittest discover -s tests -v
```

La aplicación de desarrollo queda en <http://127.0.0.1:5000> y su base se guarda
en `.local/`. `AIRSOFT_STATE_DIR` permite usar otro directorio de datos.
