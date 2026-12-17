# Portable PostgreSQL 16 on Windows

No admin, no installer, no service registration.

## Download + extract
```bash
mkdir -p /c/hermes/pg16 && cd /c/hermes/pg16
curl -sL -O https://get.enterprisedb.com/postgresql/postgresql-16.16-1-windows-x64-binaries.zip
curl -sL -O https://get.enterprisedb.com/postgresql/postgresql-16.16-1-windows-x64-binaries.zip.sha256
sha256sum pg16.zip   # compare with the .sha256 file
unzip -q -o pg16.zip # -> pgsql/bin/{initdb,pg_ctl,psql,createdb}.exe
```
(Substitute the current 16.x version in both URLs.)

## initdb
Generate the password in Python and write it to a temp `--pwfile`, never on the command line or in shell history:
```bash
PW=$(python -c "import secrets;print(secrets.token_urlsafe(24))")
printf '%s' "$PW" > pw.tmp
./pgsql/bin/initdb.exe -D C:/hermes/pg16/data -U artex --auth=scram-sha-256 --encoding=UTF8 --pwfile=C:/hermes/pg16/pw.tmp
rm -f pw.tmp
```
Store the password only in the app's own `config.json` (and delete any duplicate temp copy).

## Start detached
A foreground `pg_ctl start` keeps the server's stdout pipe open, so the terminal call hangs until timeout and the kill takes Postgres down (log shows a child dying with `exception 0xC0000142` at the next checkpoint). Use a `.ps1` launched with `powershell -File`:
```powershell
Start-Process -FilePath 'C:\hermes\pg16\pgsql\bin\pg_ctl.exe' `
  -ArgumentList @('-D','C:/hermes/pg16/data','-l','C:/hermes/pg16/pg.log','-o','"-p 5433 -h 127.0.0.1"','start') `
  -WindowStyle Hidden -RedirectStandardOutput 'C:\hermes\pg16\pgctl.out' -RedirectStandardError 'C:\hermes\pg16\pgctl.err'
```
Then `sleep 4`, `./pgsql/bin/pg_ctl.exe -D C:/hermes/pg16/data status`, and confirm `127.0.0.1:5433` is LISTENING. Port 5433 avoids clashing with any installed Postgres service. Keep a `start-pg.bat` wrapper for the logon autostart script.

## Create the database
```bash
PGPASSWORD="$PW" ./pgsql/bin/createdb.exe -h 127.0.0.1 -p 5433 -U artex artex
PGPASSWORD="$PW" ./pgsql/bin/psql.exe -h 127.0.0.1 -p 5433 -U artex -d artex -tAc "SELECT current_database()"
```

## Connect string for the app
`host=127.0.0.1 port=5433 user=artex password=<generated> dbname=artex sslmode=disable` (or the app's JSON config equivalent).
