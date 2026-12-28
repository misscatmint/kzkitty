# kzkitty

Discord bot for the CS:GO and CS2 KZ global APIs.

Available commands:

- `/pb` - show a personal best run for a given map/mode/player
- `/latest` - show the most recent run
- `/recent` - show the 5 most recent personal bests
- `/profile` - show current rank, points, and completions by tier
- `/map` - show map info, who made it, and world record times
- `/mapper` - show the maps someone made
- `/register` - register a steam profile url and default mode with the bot
- `/unregister` - unregister your steam profile
- `/mode` - change the default mode to use for commands
- `/server` - show server status (the map, who's playing, etc.)

These also work in DMs with the bot, where `/server` needs an address.

Members with the Manage Server permission can also use:

- `/setup add-server` - add a game server (the first one is the default for
  `/server`)
- `/setup edit-server` - change a server's name, location, preferred mode,
  or whether it's the default
- `/setup remove-server` - remove a server
- `/setup add-server-status` - show a server in a channel's status message,
  which updates automatically
- `/setup remove-server-status` - remove a server from a channel's status
  message, or from all of them
- `/setup list-servers` - show the servers that were added
- `/setup set-alerts` - send a message to a channel when a CS2 server responds
  to queries but isn't connected to the global API (or the API is down), and
  another when it's connected again, optionally pinging a user or role
- `/setup remove-alerts` - stop sending alerts

Alerts only cover servers in the
[CS2 global API](https://api.cs2kz.org/servers).

If the bot is removed from a Discord server, everything set up there is
deleted a week later.

To let other members use these, change `/setup` in the Integrations page of
the Discord server's settings.

<img alt="screenshot of /pb, /map, /profile" src="screenshot.png" width="672">

## Development

To set up a dev environment (with `uv`):

```sh
git clone https://github.com/misscatmint/kzkitty.git ~/src/kzkitty
cd ~/src/kzkitty
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync
```

Then, to run locally:

```sh
KZKITTY_DB=sqlite://kzkitty.db KZKITTY_DISCORD_TOKEN=... uv run -m kzkitty
```

To run the tests:

```sh
make test
```

`make livetest` checks that the bot still works with the real APIs and game
servers. To use other game servers, set `KZKITTY_TEST_CSGO_SERVER` and
`KZKITTY_TEST_CS2_SERVER` to their addresses. The CS2 server has to be in the
[CS2 global API](https://api.cs2kz.org/servers).

After changing the models in `kzkitty/models.py`, make a migration for the
database:

```sh
KZKITTY_DB=sqlite://kzkitty.db uv run tortoise makemigrations --name ...
```

The bot applies new migrations when it starts. Check them on a copy of a
database with data first, since SQLite has some limits:

- New columns that can't be null need a `db_default`.
- Changing or removing a column rebuilds its table without its
  `unique_together`, so add that back in the migration with
  `ops.RunSQL('CREATE UNIQUE INDEX ...')`.

CS:GO mappers are listed in `kzkitty/data/maps/global.toml`, since the API
doesn't have them. Each map's main mapper comes first, and bonuses made by
someone else are listed by number. `/mapper` also finds people by the other
names listed in `aliases.toml`. Changes are loaded the next time the bot
starts.

The bot ignores the release dates, the maps that ports are based on (for CS2
maps too), and the other files, which list nonglobal, replaced, and deglobaled
maps.

To update these files from the global APIs, such as after a map release:

```sh
make syncmaps
```

This adds new CS:GO maps to `global.toml`, and moves maps that became global or
no longer are. It doesn't change any other entries. Mappers of new maps have to
be filled in by hand, along with why a map was deglobaled or what replaced it.

`KZKITTY_REFRESH_DB_HOURS` can optionally be used to control how frequently
the map cache is updated from the global APIs. The default is 24 hours.

`KZKITTY_REFRESH_SERVER_MINS` controls how often the bot queries servers to
update their status messages and check for alerts.

To control timeouts, set `KZKITTY_API_TIMEOUT`, `KZKITTY_STEAM_TIMEOUT`, and
`KZKITTY_A2S_TIMEOUT` (in seconds). They default to 3, 5, and 5 seconds
respectively.

Set `KZKITTY_REST` to an `address:port` to run the bot as a REST bot, or to
`1` to listen on `0.0.0.0:8080`. This requires an internet-facing HTTPS server
to proxy to kzkitty (see [Deploying as a REST bot](#deploying-as-a-rest-bot)).

`KZKITTY_URL` can be set to kzkitty's public URL to turn server IPs into links
that launch the game and join the server. This works for CS2 servers and the
standalone CS:GO app. Servers on the `csgo_legacy` beta branch of CS2 are
shown with a note instead, since a link can't choose that branch.

The sidecar is a second process that shows the bot as online (REST bots can't
do this themselves) and serves its website:

- `/` - redirects to the bot's install link
- `/privacy` - privacy policy
- `/terms` - terms of service
- `/connect/...` - join links

The privacy policy and terms (in `kzkitty/pages`) are for the bot run by
catmint, so change them if you run your own. Run the sidecar with:

```sh
KZKITTY_DB=sqlite://kzkitty.db KZKITTY_DISCORD_TOKEN=... \
    uv run -m kzkitty sidecar
```

It listens on `KZKITTY_SIDECAR` (an `address:port`, defaulting to
`0.0.0.0:8081`).

## Deployment

To deploy with Docker Compose, use a `compose.yaml` file:

```yaml
name: kzkitty

x-hardening: &hardening
  restart: unless-stopped
  user: "1000:1000"
  cap_drop: [ALL]
  security_opt: [no-new-privileges:true]

services:
  kzkitty:
    <<: *hardening
    container_name: kzkitty
    build: https://github.com/misscatmint/kzkitty.git
    image: kzkitty
    environment:
      KZKITTY_DB: sqlite:///data/kzkitty.db
      KZKITTY_DISCORD_TOKEN: ${KZKITTY_DISCORD_TOKEN}
    volumes:
      - /etc/localtime:/etc/localtime:ro
      - ./data:/data
```

Put the Discord token in a `.env` file next to `compose.yaml`
(`KZKITTY_DISCORD_TOKEN=...`). `./data` must be writable by uid 1000. The bot
uses the host's timezone (from `/etc/localtime`) for nightly map database
refreshes. Then build and start the service:

```sh
docker compose up --build -d kzkitty
```

### Deploying as a REST bot

Replace `kzkitty.example.com` with a domain pointing at your server, and keep
the `x-hardening` block from above:

```yaml
services:
  kzkitty:
    <<: *hardening
    container_name: kzkitty
    build: https://github.com/misscatmint/kzkitty.git
    image: kzkitty
    environment:
      KZKITTY_DB: sqlite:///data/kzkitty.db
      KZKITTY_DISCORD_TOKEN: ${KZKITTY_DISCORD_TOKEN}
      KZKITTY_REST: 1
      KZKITTY_URL: https://kzkitty.example.com
    healthcheck:
      test: ["CMD", "python", "-m", "kzkitty", "healthcheck"]
      interval: 30s
      timeout: 10s
    volumes:
      - /etc/localtime:/etc/localtime:ro
      - ./data:/data

  kzkitty-sidecar:
    <<: *hardening
    container_name: kzkitty-sidecar
    build: https://github.com/misscatmint/kzkitty.git
    image: kzkitty
    command: ["python", "-m", "kzkitty", "sidecar"]
    environment:
      KZKITTY_DB: sqlite:///data/kzkitty.db
      KZKITTY_DISCORD_TOKEN: ${KZKITTY_DISCORD_TOKEN}
    volumes:
      - /etc/localtime:/etc/localtime:ro
      - ./data:/data

  caddy:
    <<: *hardening
    container_name: caddy
    image: caddy:2
    command: ["caddy", "run", "--config", "/data/Caddyfile",
              "--adapter", "caddyfile"]
    environment:
      XDG_CONFIG_HOME: /data/config
    ports:
      - "80:80"
      - "443:443"
      - "443:443/udp"
    volumes:
      - ./caddy:/data
```

`./caddy` must also be writable by uid 1000. Docker doesn't restart
containers that fail the health check, so it only affects their status.

Create `./caddy/Caddyfile`:

```
kzkitty.example.com {
	handle /interactions {
		rewrite * /
		reverse_proxy kzkitty:8080 {
			lb_try_duration 2500ms
			lb_try_interval 100ms
		}
	}
	handle {
		reverse_proxy kzkitty-sidecar:8081 {
			lb_try_duration 10s
			lb_try_interval 100ms
		}
	}
}
```

The `lb_try` options make Caddy hold requests while kzkitty restarts, so most
of them still work during an update. The bot's limit is shorter because
Discord only waits 3 seconds for a response.

Build and start everything:

```sh
docker compose up --build -d
```

Finally, in the Discord developer portal, set the application's
"Interactions Endpoint URL" to `https://kzkitty.example.com/interactions`.
Discord checks the URL when you save it, so the bot must already be running.
Set the terms of service and privacy policy URLs there too, to
`https://kzkitty.example.com/terms` and
`https://kzkitty.example.com/privacy`.

If Caddy logs a permission error binding ports 80 or 443, add
`sysctls: [net.ipv4.ip_unprivileged_port_start=0]` to the `caddy` service.

### Backups

To back up the database every day, add this service:

```yaml
  kzkitty-backup:
    <<: *hardening
    container_name: kzkitty-backup
    build: https://github.com/misscatmint/kzkitty.git
    image: kzkitty
    command:
      - sh
      - -c
      - |
        while true; do
          python -m sqlite3 /data/kzkitty.db \
            "VACUUM INTO '/backups/kzkitty-$$(date +%F-%H%M%S).db'" \
            && find /backups -name 'kzkitty-*.db' -mtime +14 -delete
          sleep 1d
        done
    volumes:
      - /etc/localtime:/etc/localtime:ro
      - ./data:/data
      - ./backups:/backups
```

`./backups` must be writable by uid 1000. Backups are also made whenever the
service starts, and deleted after about two weeks. They're on the same machine
as the database, so copy them somewhere else too.

To restore a backup, stop all of the services, delete `kzkitty.db-wal` and
`kzkitty.db-shm` from `./data` if they exist, and replace `./data/kzkitty.db`
with the backup.

### Rootless Docker

Under rootless Docker, change `user` in `x-hardening` to `"0:0"`. Container
root maps to your own (unprivileged) user, which owns `./data`, `./backups`,
and `./caddy`, while uid 1000 would map to a subordinate ID that can't write
them. Rootless Docker also can't publish host ports below 1024 by default, so
allow them for Caddy on the host:

```sh
echo 'net.ipv4.ip_unprivileged_port_start=80' \
    | sudo tee /etc/sysctl.d/99-rootless-ports.conf
sudo sysctl --system
```

### Discord application

Note that you will need to visit https://discord.com/developers/applications
to create an application for the bot. This will give you the Discord token
needed above. The bot only requires `application.commands` and `bot` OAuth2
scopes. For bot permissions, only `send messages` and `send messages in
threads` are needed.

On the application's Installation page, enable both "User Install" and "Guild
Install". Users who add the bot to their own account can use all of its
commands except `/setup` in any server or DM.
