#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

name=legacy-sourcepoint
container=sourcepoint_db_dev
root="$HOME/.config/sourcepoint"
backup_dir="$root/backups/$name"
keydir="$root/keys"
key="$keydir/$name-backup.key"
mkdir -p "$backup_dir" "$keydir"
chmod 700 "$backup_dir" "$keydir"
work=$(mktemp -d "$backup_dir/.backup.XXXXXX")
trap 'rm -f -- "$work/archive.dump" "$work/archive.dump.enc" "$work/manifest.txt"; rmdir "$work"' EXIT
if [[ ! -s "$key" ]]; then
  openssl rand -base64 48 > "$work/backup.key"
  ln "$work/backup.key" "$key" || test -s "$key"
  rm -- "$work/backup.key"
fi
chmod 600 "$key"

database=$(docker exec sourcepoint_app python -c '
import os
from urllib.parse import unquote, urlsplit
name = unquote(urlsplit(os.environ["DATABASE_URL"]).path.removeprefix("/"))
if not name:
    raise SystemExit("The application database could not be identified.")
print(name)
')
docker exec "$container" sh -ceu \
  'export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_dump -U "$POSTGRES_USER" -d "$1" --format=custom --no-owner' _ "$database" \
  > "$work/archive.dump"
test -s "$work/archive.dump"
openssl enc -aes-256-cbc -salt -pbkdf2 -iter 200000 -pass "file:$key" \
  -in "$work/archive.dump" -out "$work/archive.dump.enc"
# Stream a decrypted copy through the matching PostgreSQL tools. No database is modified.
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$key" \
  -in "$work/archive.dump.enc" | docker exec -i "$container" pg_restore --no-owner --file=/dev/null
original=$(shasum -a 256 "$work/archive.dump" | awk '{print $1}')
verified=$(openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$key" \
  -in "$work/archive.dump.enc" | shasum -a 256 | awk '{print $1}')
[[ "$original" == "$verified" ]]
timestamp=$(date -u +%Y%m%dT%H%M%SZ)
destination="$backup_dir/$timestamp-${GITHUB_RUN_ID:-manual}"
mkdir -m 700 "$destination"
printf 'Created %s UTC\nPlaintext SHA-256 %s\n' "$timestamp" "$original" > "$work/manifest.txt"
mv "$work/archive.dump.enc" "$work/manifest.txt" "$destination/"
echo "An encrypted $name backup passed decryption, checksum and archive validation."
