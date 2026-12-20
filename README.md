# ekzexport

This is an exporter for EKZ data provided on the https://my.ekz.ch customer portal
written in Python. It uses your credentials to login and then calls the EKZ API
the website uses to directly export the data. Data can be synced to a CSV file,
InfluxDB, JSON, a SQL database via SQLAlchemy, or VictoriaMetrics.

## Installing

Get it from PyPI using `uv` or `pip`:

```console
$ uv tool install ekzexport
```

Or run it directly without installing:

```console
$ uvx ekzexport --help
```

Using `pip`:

```console
$ python -m pip install ekzexport
```

If you want to export to InfluxDB, install the optional `influx` extra:

```console
$ uv tool install "ekzexport[influx]"
$ python -m pip install "ekzexport[influx]"
```

If you want to export to a SQL database via SQLAlchemy (SQLite works out of the box),
install the optional `sql` extra — or one of the driver convenience extras (`mariadb`,
`mysql`, `postgres`):

```console
$ uv tool install "ekzexport[sql]"
$ uv tool install "ekzexport[mariadb]"   # or mysql / postgres
$ python -m pip install "ekzexport[sql]" # or mariadb / mysql / postgres
```

For any other SQLAlchemy-supported database, install its DBAPI driver alongside `ekzexport[sql]`:

```console
$ uv tool install --with <driver> "ekzexport[sql]"
$ python -m pip install "ekzexport[sql]" <driver>
```

You can then use the `ekzexport` CLI.

## Example Usage

To authenticate, you can either put your credentials into a JSON file
`ekzexport.json` in your home directory:

```json
{
  "user": "myusername",
  "password": "mypassword"
}
```

> [!IMPORTANT]
> myEKZ now requires second-factor authentication (either SMS or a TOTP authenticator app).
> If you use SMS, myEKZ will send you a code on every run of `ekzexport` (requiring interactive
> entry). For unattended or periodic exports, setting up a TOTP authenticator app is strongly
> recommended.

### Setting up TOTP Authentication

1. Log in at https://my.ekz.ch in your browser.
2. Open the dropdown with your email address in the top-right corner and select
   **"Passwort und 2FA verwalten"**.
3. Under **"Zwei-Faktor-Authentifizierung"**, click **"Authenticator-Anwendung einrichten"**.
4. On the next page, click **"Sie können den QR-Code nicht scannen?"** and copy the 8×4 character
   secret code.
5. Put your credentials and that secret code into `ekzexport.json` (in your home directory or
   current working directory):

   ```json
   {
     "user": "myusername",
     "password": "mypassword",
     "otp": "AAAA BBBB CCCC DDDD EEEE FFFF GGGG HHHH"
   }
   ```

6. Confirm the setup on myEKZ by entering a 6-digit TOTP code — either by also adding the secret
   to a TOTP authenticator app on your phone, or directly by running:

   ```console
   $ ekzexport totp
   ```

   If your username and password are already in `ekzexport.json`, you can also pass the secret
   via `--otp` without saving it to the file first:

   ```console
   $ ekzexport --otp "AAAA BBBB CCCC DDDD EEEE FFFF GGGG HHHH" totp
   ```

7. Delete the SMS 2FA credential on the same **"Passwort und 2FA verwalten"** page. Because myEKZ
   requires setting up SMS 2FA first, it stays active as a 2FA credential and myEKZ will keep
   prompting for SMS codes even after adding a TOTP authenticator app until you remove it.

   > [!NOTE]
   > Removing the SMS 2FA credential pops up a scary-sounding confirmation dialog:
   > **"Zugangsdaten deaktivieren — Möchten Sie ihre Zugangsdaten deaktivieren?"** with a
   > **"Löschung bestätigen"** button. This is a misleading translation of *"deactivate credential"*
   > and only removes that SMS 2FA method, **not** your myEKZ login or account.

Instead of the JSON config file, you can also use the `--user`, `--password`, and `--otp`
CLI options directly. The following examples use a JSON file.

First, list your contracts to find the installation ID of interest:

```console
$ ekzexport overview
                                        Contracts                                        
                  ╷                                      ╷              ╷
  Installation ID │ Address                              │ Move-in Date │ Move-out Date 
╺━━━━━━━━━━━━━━━━━┿━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┿━━━━━━━━━━━━━━┿━━━━━━━━━━━━━━━╸
  123             │ Somestreet 1, 8000 Someplace         │ 2010-01-01   │ 2020-01-01
  456             │ Some Other Street 2, 8001 Otherplace │ 2020-01-02   │
                  ╵                                      ╵              ╵
```

With the installation ID, we can then figure out what kind of data is available
for your account:

```console
$ ekzexport installation 456 properties
                 Properties                 
                 ╷            ╷
  Property       │ From       │ Until      
╺━━━━━━━━━━━━━━━━┿━━━━━━━━━━━━┿━━━━━━━━━━━━╸
  CONTRACT       │ 2020-01-02 │ 2024-05-01
  SMART_METER    │ 2020-01-02 │ 2024-05-01
  VERB_15MIN     │ 2020-01-02 │ 2024-05-01
  VERB_TAG_EDM   │ 2020-01-02 │ 2024-05-01
  VERB_TAG_METER │ 2020-01-02 │ 2024-05-01
                 ╵            ╵
```

If you do not see any entry for 15 minute values, you likely have to enable
granular data on myEKZ first.

You can print consumption data to get an idea what is available:

```console
$ ekzexport installation 456 data --type PK_VERB_TAG_EDM --from 2024-04-01 --to 2024-04-02 show
                 Consumption Data                 
                      ╷        ╷        ╷
  Time                │ kWh    │ Tariff │ Status 
╺━━━━━━━━━━━━━━━━━━━━━┿━━━━━━━━┿━━━━━━━━┿━━━━━━━━╸
  2024-04-01 00:00:00 │ 12.123 │ NT     │ VALID
  2024-04-01 00:00:00 │ 10.123 │ HT     │ VALID
  2024-04-02 00:00:00 │ 12.678 │ NT     │ VALID
  2024-04-02 00:00:00 │ 8.678  │ HT     │ VALID
                      ╵        ╵        ╵
```

But the more interesting use-case is to export data. Available exporters are:

 - `csv` to sync data to a CSV file in the same format as myEKZ offers
 - `influxdb` to sync data to an InfluxDB 2.x server
 - `json` to export raw API responses as JSON (to stdout or a file)
 - `sql` to sync data to any SQLAlchemy-supported SQL database
 - `victoriametrics` to sync data to VictoriaMetrics (no optional extra required)

The CLI's help command will provide further detail on the exporter-specific
options, for example:

```console
$ ekzexport installation 456 data export csv --help
```

For the `sql` exporter, pass `--create-table` on the first run to create the target
table (without it, the export fails fast if the table is missing). To avoid putting
database credentials on the command line, you can set `EKZEXPORT_SQL_URL`:

```console
$ export EKZEXPORT_SQL_URL="sqlite:///ekz.db"
$ ekzexport installation 456 data export sql --create-table
```

For the `victoriametrics` exporter, tariff is stored in the `niedertarif` label (`"false"`
for HT, `"true"` for NT) to match InfluxDB. Custom labels can be attached with repeatable
`-L/--label KEY=VALUE` options, and connection details can be passed via environment variables:

```console
$ export EKZEXPORT_VM_URL="http://localhost:8428"
$ ekzexport installation 456 data export victoriametrics -L location=home
```

For single-node VictoriaMetrics, `--url` (`EKZEXPORT_VM_URL`) is all you need. The optional
`--query-url` (`EKZEXPORT_VM_QUERY_URL`) defaults to `--url` and is only needed for cluster
setups with separate `vminsert` and `vmselect` endpoints.

## Running Exports Periodically

If you're using a Linux distribution using systemd, you can create a service
and trigger to run the export periodically. To do so, create
`/etc/systemd/system/ekzexport.service` with something like:

```ini
[Unit]
Description=Pull EKZ data

[Service]
Type=oneshot
ExecStart=/path/to/ekzexport/venv/bin/ekzexport installation 456 data export csv -f data.csv
WorkingDirectory=/path/to/ekzexport
```

This example assumes you created a Python virtualenv to install ekzexport
in (which keeps the dependencies local in the venv). You can also
set up an `OnFailure` hook to send emails in case the export fails.

A corresponding timer can look something like this in `/etc/systemd/system/ekzexport.timer`:

```ini
[Unit]
Description=Run ekzexport once a day

[Timer]
OnCalendar=*-*-* 04:00:00
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
```

Please keep the randomized delay to avoid myEKZ getting a flood of requests
at exactly 04:00 every night. Remember to enable and start the timer.

## LEG Data

If you are a manager of an LEG, you can also get data about the LEGs you
manage. For example, the list the LEGs your account is managing, run:

```console
$ ekzexport legs
                                   Legs                                    
                                   ╷                                       
  LEG ID                           │ Leg Name                              
╺━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┿━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╸
  0123456789ABCDEF123456789ABCDEF1 │ My awesome LEG number 1              
  0123456789ABCDEF123456789ABCDEF2 │ My awesome LEG number 2                
```

See help output for more LEG commands.

## Development

This project uses [uv](https://docs.astral.sh/uv/) for dependency management, building, linting, type checking, and testing:

```console
$ uv sync --all-extras
$ uv run --all-extras ruff check
$ uv run --all-extras ruff format --check
$ uv run --all-extras ty check
$ uv run --all-extras pytest --cov --cov-report=term-missing
$ uv build
```

### Releasing

PyPI releases are published automatically via GitHub Actions Trusted Publishing (OIDC) when a GitHub Release is published for a `vX.Y.Z` tag matching `pyproject.toml`:

```console
$ uv version --bump patch   # or minor / major
$ git add pyproject.toml uv.lock
$ git commit -m "Bump version"
$ git tag vX.Y.Z
$ git push && git push --tags
```

Then create a GitHub Release for `vX.Y.Z`.
