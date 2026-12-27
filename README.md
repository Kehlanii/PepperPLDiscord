# PepperPL Discord Bot

Discord bot that reads deals from Pepper.pl's public RSS feed. Group pages are an extra, used when Pepper serves them. Alerts come as private messages; digests go to channels. Built with `discord.py`, `selectolax` parses the feed and pages.

## Requirements

- Python 3.10+
- [uv](https://github.com/astral-sh/uv) (package manager)
- Discord bot token with the Message Content intent enabled (`bot.py` asks for it)
- Channel permissions: View Channel, Send Messages, Embed Links, **Read Message History** (after a crash the bot looks whether a message arrived; without it a deal can be shown twice), Manage Messages for `/pepperclean`, `p clean` and for deleting typed commands

## Setup

```bash
git clone https://github.com/Kehlanii/PepperPLDiscord.git
cd PepperPLDiscord
cp .env.example .env  # edit with your token
uv sync
uv run bot.py
```

### `.env` file

```env
DISCORD_BOT_TOKEN=your_token_here
FLIGHT_CHANNEL_ID=your_channel_id
FLIGHT_SCHEDULE_HOUR=8
```

| Variable | Meaning |
|----------|---------|
| `DISCORD_BOT_TOKEN` | Discord bot token |
| `FLIGHT_CHANNEL_ID` | Channel for the daily flight digest; without it there is none |
| `FLIGHT_SCHEDULE_HOUR` | Hour of the flight digest, 0 to 23, Polish time (default 8) |

## Commands

### Slash Commands

| Command | What it does |
|---------|-------------|
| `/pepper <query>` | Search the deals the bot has kept from the feed in the last 14 days: no request to Pepper, newest first, at most 20, temperature unknown |
| `/pepperhot` | Top deals from Pepper's front page |
| `/pepper_group <slug>` | Top deals from a group page (e.g. `elektronika`, `gry`) |
| `/pepperclean [limit]` | Delete the bot's messages among the last N of the channel (default 20, admin only) |
| `/flynow` | Send a preview of the flight digest to the current channel (admin only) |

`/pepperhot`, `p hot`, `/pepper_group` and `p group:` read Pepper's pages. For these commands a page is read at most once in 5 minutes. While Pepper refuses them or the bot cannot read them, the answer says so and since when.

#### PepperWatch (alert system)

| Command | What it does |
|---------|-------------|
| `/pepperwatch add <query> [max_price]` | Watch a phrase, get a private message when a deal matches |
| `/pepperwatch list` | Show your active alerts |
| `/pepperwatch remove <query>` | Stop watching a phrase |

#### Category Automation

| Command | What it does |
|---------|-------------|
| `/category add <slug> <freq> <time> <channel> [day] [date] [min_temp] [max_price] [words]` | Add a scheduled digest (admin only) |
| `/category list` | Show all categories |
| `/category words <slug> <words>` | Change the words used for the feed (admin only) |
| `/category remove <slug>` | Remove a category (admin only) |
| `/category trigger <slug>` | Send a preview of the digest to its channel; the scheduled one still comes (admin only) |
| `/category pause <slug>` | Pause a category (admin only) |
| `/category resume <slug>` | Resume a paused category (admin only) |
| `/category preview <slug>` | Preview deals from the group page before adding a category |

### Text Commands (prefix: `p `)

All text commands use the `p ` prefix (with a space).

| Command | What it does |
|---------|-------------|
| `p <query>` | Search the deals the bot has kept from the feed in the last 14 days: no request to Pepper, newest first, at most 20, temperature unknown |
| `p hot` | Top deals from Pepper's front page |
| `p group:<slug>` | Top deals from a group page |
| `p preview:<slug>` | Preview deals from the group page |
| `p watch:<query>` | Watch a phrase, get a private message when a deal matches |
| `p watch:<query> < 500` | Watch with a price limit |
| `p unwatch:<query>` | Stop watching a phrase |
| `p alerts` or `p list` | Show your alerts |
| `p fly` | Send a preview of the flight digest to the flight channel (admin only, from that channel's server) |
| `p clean [N]` | Delete the bot's messages among the last N of the channel (default 20, admin only) |
| `p cat list` | List categories (admin only) |
| `p cat add:<slug> <freq> <time> <#channel> [day] [date] [min:N] [max:N] [words:a, b]` | Add a digest (admin only) |
| `p cat words:<slug> a, b, -c` | Change the words used for the feed (admin only) |
| `p cat rm:<slug>` | Remove a category (admin only) |
| `p cat pause:<slug>` | Pause a category (admin only) |
| `p cat resume:<slug>` | Resume a category (admin only) |
| `p cat run:<slug>` | Send a preview of the digest to its channel; the scheduled one still comes (admin only) |

### Category Schedule Examples

```
# Daily at 9:00 to #deals channel
p cat add:elektronika daily 09:00 #deals

# Weekly on Monday at 18:00 with min temperature 100°
p cat add:gry weekly 18:00 #gaming monday min:100

# Monthly on the 1st at 10:00 with max price 500 PLN
p cat add:lego monthly 10:00 #lego 1 max:500

# Also take deals from the news feed by words, without laptops
p cat add:monitory daily 09:00 #deals words:monitor, oled, -laptop

# Same thing with slash command
/category add slug:elektronika frequency:daily time:09:00 channel:#deals
```

### Available Category Slugs

These are Pepper.pl group slugs you can use:

`bilety-lotnicze` · `podzespoly-komputerowe` · `smartfony` · `gry` · `lego` · `laptopy` · `dom-i-ogrod` · `narzedzia` · `elektronika` · `konsole` · `moda-i-akcesoria` · `zabawki` · `sport-i-wypoczynek` · `ksiazki` · `zdrowie-i-uroda` · `jedzenie-i-napoje` · `dom-i-meble` · `tv-audio-foto` · `auto-moto`

Any valid Pepper.pl group slug works — these are just the ones with built-in emoji.

## Alerts

An alert matches a deal when every word of the phrase begins a word of the title; case and Polish letters do not matter. A phrase has at most 100 characters. A person has at most 10 alerts.

Alerts are checked every 15 minutes. A deal goes to a person once, also when two phrases match. There is no temperature limit. With a price limit, a deal without a price passes only when its title says it is free. A refused message is tried again until the deal is 24 hours old.

## Digests

Digests run in Polish time (Europe/Warsaw), summer and winter. They can be daily, weekly, biweekly or monthly. Monthly on day 29, 30 or 31 means the last day of a shorter month. A run missed while the bot was off is made up at the next start (several missed runs become one late digest). More than 10 deals come as several messages.

The flight digest is one of them: daily, at `FLIGHT_SCHEDULE_HOUR` in `FLIGHT_CHANNEL_ID` from `.env`.

A digest with words reads the group page and the feed. A digest without words reads only the group page. A temperature limit refuses deals from the feed, because the feed gives no temperature. A price limit works like an alert's, but 0 means no limit. Words filter the feed; deals from the group page are taken as they are.

Words are given as `words:a, b, -c`. Every entry is matched like a phrase (every word begins a title word, case and Polish letters do not matter, at most 100 characters). An entry with `-` excludes deals whose title matches it. There must be at least one entry to look for. The whole list has at most 1000 characters. `podzespoly-komputerowe` and `bilety-lotnicze` have starting lists; `p cat words:<slug> ...` and `/category words` change the words.

- `podzespoly-komputerowe`: procesor, ryzen, core ultra, kart graficzn, geforce, rtx, radeon, płyt główn, pamię ram, ddr4, ddr5, ssd, nvme, dysk hdd, zasilacz, obudow, chłodzeni, wentylator pwm, wentylator arctic; excludes laptop, notebook, macbook, thinkpad
- `bilety-lotnicze`: lot, wylot, ryanair, wizz, samolot, bagaż rejestrowan; only the Podróże category

## When Pepper refuses the bot

When Pepper refuses requests, the bot asks again rarely: the feed after 1 hour, then every 6 hours; group pages after 1 and 6 hours, then once a day. It does not get around the block.

The owner of the Discord application gets one private message when a refusal starts and one when it is over. Start titles: `⚠️ Pepper: feed blocked since YYYY-MM-DD HH:MM` or `⚠️ Pepper: group pages blocked since YYYY-MM-DD HH:MM`; the state can also be `unreadable` or `down`. End titles: `✅ Pepper: feed works again` or `✅ Pepper: group pages work again`. The bot writes after it is sure it is not a short glitch: two refused or unreadable answers in a row (the same unreadable group page asked for again by a command counts once), or three hours without an answer.

Digests with words go on from the feed; their embed says `⚠️ Group pages blocked since YYYY-MM-DD HH:MM: new deals come from the news feed, without temperature.` It says `unreadable` instead of `blocked` when Pepper answers but the bot cannot read the page. A digest without words has nothing to show and says so.

## Project Structure

```
├── bot.py                  # Entry point, PepperBot class
├── cogs/
│   ├── search.py           # /pepper, /pepperhot, /pepper_group, /pepperclean
│   ├── alerts.py           # /pepperwatch, alert loop, private messages
│   ├── categories.py       # /category commands, p cat commands, preview
│   ├── digests.py          # Loop that sends scheduled digests
│   ├── flights.py          # /flynow, p fly
│   ├── notices.py          # Loop that checks source status for owner notices
│   └── text_commands.py    # 'p ' prefix router
├── utils/
│   ├── config.py           # Constants and env vars
│   ├── db.py               # SQLite (aiosqlite, WAL mode)
│   ├── migrations.py       # Runs migrations/, version in PRAGMA user_version, backup before rewrites
│   ├── source.py           # RSS feed and group pages: polite requests, blocked state
│   ├── source_parsers.py   # Feed and page parsers (selectolax)
│   ├── deal.py             # Deal
│   ├── alerts.py           # Alert commands, which phrases a deal fits
│   ├── phrases.py          # Phrase matching and price caps
│   ├── outbox.py           # Deliveries: what was sent, waits or expired
│   ├── notices.py          # Owner notices: when to tell the owner and the texts
│   ├── category_manager.py # Checks for the /category commands
│   ├── timetable.py        # When a digest runs next, which run is due
│   ├── digests.py          # Scheduled digests and the flight digest
│   ├── digest_content.py   # Which deals a digest shows and how
│   ├── words.py            # Digest words, starting lists per group
│   ├── pricing.py          # Polish price string parser
│   ├── embeds.py           # Shared embed helpers
│   ├── views.py            # Deal paginator (buttons)
│   ├── channels.py         # Channel lookup and purgeable channel types
│   ├── permissions.py      # Admin check and command error answers
│   └── shutdown.py         # Waits for running tasks at shutdown
├── migrations/             # SQL migrations
├── scripts/
│   └── pre-commit.sh       # Pre-commit hook
├── pyproject.toml
└── pepper.service          # systemd unit file
```

## Running as a Service

```bash
sudo cp pepper.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable pepper
sudo systemctl start pepper

# Check logs
journalctl -u pepper -f
```

The database is upgraded at the first start. Before it rewrites data, the bot writes a copy of the database to `pepperbot.before-v3.db` beside it. Stop with `sudo systemctl stop pepper`: the bot ends its running messages first (up to about half a minute).

## Dev

```bash
uv sync --frozen --extra dev --group test
uv run ruff check .           # lint
uv run mypy                   # type check
uv run pytest -q -n 6         # tests
```

The pre-commit hook is `scripts/pre-commit.sh`; its first line says how to install it:

```bash
printf '#!/bin/sh\nexec sh scripts/pre-commit.sh\n' > .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
```

The hook runs `ruff check .`, `mypy` and `pytest -q -W error -n 6`.

---

# PepperPL Discord Bot (PL)

Bot Discord, który czyta okazje z publicznego kanału RSS Pepper.pl. Strony grup są dodatkiem, używanym, gdy Pepper je udostępnia. Alerty przychodzą w wiadomości prywatnej, podsumowania trafiają na kanały. Zbudowany z `discord.py`, `selectolax` parsuje kanał i strony.

## Wymagania

- Python 3.10+
- [uv](https://github.com/astral-sh/uv) (menedżer pakietów)
- Token bota Discord z włączoną intencją Message Content (`bot.py` o nią prosi)
- Uprawnienia na kanałach bota: View Channel, Send Messages, Embed Links, **Read Message History** (po awarii bot sprawdza, czy wiadomość dotarła; bez tego okazja może zostać pokazana dwa razy), Manage Messages do `/pepperclean`, `p clean` i usuwania wpisanych komend

## Instalacja

```bash
git clone https://github.com/Kehlanii/PepperPLDiscord.git
cd PepperPLDiscord
cp .env.example .env  # wpisz swój token
uv sync
uv run bot.py
```

### Plik `.env`

```env
DISCORD_BOT_TOKEN=twoj_token
FLIGHT_CHANNEL_ID=id_kanalu
FLIGHT_SCHEDULE_HOUR=8
```

| Zmienna | Znaczenie |
|---------|-----------|
| `DISCORD_BOT_TOKEN` | Token bota Discord |
| `FLIGHT_CHANNEL_ID` | Kanał codziennego podsumowania lotów; bez niego podsumowania nie ma |
| `FLIGHT_SCHEDULE_HOUR` | Godzina podsumowania lotów, 0 do 23, czas polski (domyślnie 8) |

## Komendy

### Komendy Slash

| Komenda | Opis |
|---------|------|
| `/pepper <zapytanie>` | Szuka okazji zachowanych przez bota z kanału RSS z ostatnich 14 dni: bez zapytania do Peppera, najnowsze najpierw, najwyżej 20, temperatura nieznana |
| `/pepperhot` | Najgorętsze okazje ze strony głównej Peppera |
| `/pepper_group <slug>` | Okazje ze strony grupy (np. `elektronika`, `gry`) |
| `/pepperclean [limit]` | Usuń wiadomości bota spośród ostatnich N na kanale (domyślnie 20, tylko admin) |
| `/flynow` | Wyślij podgląd podsumowania lotów na bieżący kanał (tylko admin) |

`/pepperhot`, `p hot`, `/pepper_group` i `p group:` czytają strony Peppera. Dla tych komend strona jest czytana najwyżej raz na 5 minut. Gdy Pepper odmawia albo bot nie może ich odczytać, odpowiedź mówi o tym i podaje od kiedy.

#### PepperWatch (system alertów)

| Komenda | Opis |
|---------|------|
| `/pepperwatch add <fraza> [max_price]` | Obserwuj frazę, dostaniesz wiadomość prywatną, gdy pojawi się pasująca okazja |
| `/pepperwatch list` | Pokaż aktywne alerty |
| `/pepperwatch remove <fraza>` | Przestań obserwować frazę |

#### Automatyzacja Kategorii

| Komenda | Opis |
|---------|------|
| `/category add <slug> <częstotliwość> <czas> <kanał> [dzień] [data] [min_temp] [max_price] [words]` | Dodaj zaplanowane podsumowanie (tylko admin) |
| `/category list` | Pokaż wszystkie kategorie |
| `/category words <slug> <słowa>` | Zmień słowa używane dla kanału RSS (tylko admin) |
| `/category remove <slug>` | Usuń kategorię (tylko admin) |
| `/category trigger <slug>` | Wyślij podgląd podsumowania na jego kanał; zaplanowane i tak przyjdzie (tylko admin) |
| `/category pause <slug>` | Wstrzymaj kategorię (tylko admin) |
| `/category resume <slug>` | Wznów kategorię (tylko admin) |
| `/category preview <slug>` | Podgląd okazji ze strony grupy przed dodaniem kategorii |

### Komendy Tekstowe (prefix: `p `)

Wszystkie komendy tekstowe używają prefixu `p ` (ze spacją).

| Komenda | Opis |
|---------|------|
| `p <zapytanie>` | Szuka okazji zachowanych przez bota z kanału RSS z ostatnich 14 dni: bez zapytania do Peppera, najnowsze najpierw, najwyżej 20, temperatura nieznana |
| `p hot` | Najgorętsze okazje ze strony głównej Peppera |
| `p group:<slug>` | Okazje ze strony grupy |
| `p preview:<slug>` | Podgląd okazji ze strony grupy |
| `p watch:<fraza>` | Obserwuj frazę, dostaniesz wiadomość prywatną, gdy pojawi się pasująca okazja |
| `p watch:<fraza> < 500` | Obserwuj z limitem ceny |
| `p unwatch:<fraza>` | Przestań obserwować frazę |
| `p alerts` lub `p list` | Pokaż alerty |
| `p fly` | Wyślij podgląd podsumowania lotów na kanał lotów (tylko admin, z serwera tego kanału) |
| `p clean [N]` | Usuń wiadomości bota spośród ostatnich N na kanale (domyślnie 20, tylko admin) |
| `p cat list` | Lista kategorii (tylko admin) |
| `p cat add:<slug> <freq> <czas> <#kanał> [dzień] [data] [min:N] [max:N] [words:a, b]` | Dodaj podsumowanie (tylko admin) |
| `p cat words:<slug> a, b, -c` | Zmień słowa używane dla kanału RSS (tylko admin) |
| `p cat rm:<slug>` | Usuń kategorię (tylko admin) |
| `p cat pause:<slug>` | Wstrzymaj kategorię (tylko admin) |
| `p cat resume:<slug>` | Wznów kategorię (tylko admin) |
| `p cat run:<slug>` | Wyślij podgląd podsumowania na jego kanał; zaplanowane i tak przyjdzie (tylko admin) |

### Przykłady Konfiguracji Kategorii

```
# Codziennie o 9:00 na kanał #deals
p cat add:elektronika daily 09:00 #deals

# Co tydzień w poniedziałek o 18:00, min temperatura 100°
p cat add:gry weekly 18:00 #gaming monday min:100

# Co miesiąc 1. dnia o 10:00, max cena 500 zł
p cat add:lego monthly 10:00 #lego 1 max:500

# Także okazje z kanału RSS według słów, bez laptopów
p cat add:monitory daily 09:00 #deals words:monitor, oled, -laptop

# To samo komendą slash
/category add slug:elektronika frequency:daily time:09:00 channel:#deals
```

### Dostępne Slugi Kategorii

To slugi grup Pepper.pl, których możesz użyć:

`bilety-lotnicze` · `podzespoly-komputerowe` · `smartfony` · `gry` · `lego` · `laptopy` · `dom-i-ogrod` · `narzedzia` · `elektronika` · `konsole` · `moda-i-akcesoria` · `zabawki` · `sport-i-wypoczynek` · `ksiazki` · `zdrowie-i-uroda` · `jedzenie-i-napoje` · `dom-i-meble` · `tv-audio-foto` · `auto-moto`

Każdy poprawny slug grupy Pepper.pl działa — te mają wbudowane emoji.

## Alerty

Alert pasuje do okazji, gdy każde słowo frazy zaczyna słowo tytułu; wielkość liter i polskie znaki nie mają znaczenia. Fraza ma najwyżej 100 znaków. Jedna osoba ma najwyżej 10 alertów.

Alerty są sprawdzane co 15 minut. Okazja trafia do osoby raz, także gdy pasują dwie frazy. Nie ma limitu temperatury. Z limitem ceny okazja bez ceny przechodzi tylko wtedy, gdy tytuł mówi, że jest darmowa. Odrzucona wiadomość jest próbowana ponownie, dopóki okazja nie ma 24 godzin.

## Podsumowania

Podsumowania działają w czasie polskim (Europe/Warsaw), zimą i latem. Mogą być dzienne, tygodniowe, dwutygodniowe lub miesięczne. Miesięczne na dzień 29, 30 lub 31 oznacza ostatni dzień krótszego miesiąca. Przebieg pominięty, gdy bot nie działał, jest nadrabiany przy następnym starcie (kilka pominiętych przebiegów to jedno spóźnione podsumowanie). Więcej niż 10 okazji idzie w kilku wiadomościach.

Podsumowanie lotów jest jednym z nich: codziennie, o `FLIGHT_SCHEDULE_HOUR` na `FLIGHT_CHANNEL_ID` z `.env`.

Podsumowanie ze słowami czyta stronę grupy i kanał RSS. Podsumowanie bez słów czyta tylko stronę grupy. Limit temperatury odrzuca okazje z kanału RSS, bo kanał nie podaje temperatury. Limit ceny działa jak w alercie, ale 0 oznacza brak limitu. Słowa filtrują kanał RSS; okazje ze strony grupy są brane bez zmian.

Słowa podaje się jako `words:a, b, -c`. Każdy wpis pasuje jak fraza (każde słowo zaczyna słowo tytułu, wielkość liter i polskie znaki nie mają znaczenia, najwyżej 100 znaków). Wpis z `-` wyklucza okazje, których tytuł do niego pasuje. Musi być co najmniej jeden wpis do szukania. Cała lista ma najwyżej 1000 znaków. `podzespoly-komputerowe` i `bilety-lotnicze` mają listy początkowe; `p cat words:<slug> ...` i `/category words` zmieniają słowa.

- `podzespoly-komputerowe`: procesor, ryzen, core ultra, kart graficzn, geforce, rtx, radeon, płyt główn, pamię ram, ddr4, ddr5, ssd, nvme, dysk hdd, zasilacz, obudow, chłodzeni, wentylator pwm, wentylator arctic; wyklucza laptop, notebook, macbook, thinkpad
- `bilety-lotnicze`: lot, wylot, ryanair, wizz, samolot, bagaż rejestrowan; tylko kategoria Podróże

## Gdy Pepper odmawia botowi

Gdy Pepper odrzuca zapytania, bot pyta ponownie rzadko: kanał RSS po 1 godzinie, potem co 6 godzin; strony grup po 1 i 6 godzinach, potem raz na dobę. Nie próbuje obejść blokady.

Właściciel aplikacji Discord dostaje jedną wiadomość prywatną, gdy odmowa się zaczyna, i jedną, gdy się kończy. Tytuły początkowe: `⚠️ Pepper: feed blocked since YYYY-MM-DD HH:MM` lub `⚠️ Pepper: group pages blocked since YYYY-MM-DD HH:MM`; stan może być też `unreadable` lub `down`. Tytuły końcowe: `✅ Pepper: feed works again` lub `✅ Pepper: group pages work again`. Bot pisze, gdy ma pewność, że to nie krótka awaria: dwie odmowy lub nieczytelne odpowiedzi z rzędu (ta sama nieczytelna strona grupy, o którą znów pyta komenda, liczy się raz) albo trzy godziny bez odpowiedzi.

Podsumowania ze słowami idą dalej z kanału RSS; ich embed mówi `⚠️ Group pages blocked since YYYY-MM-DD HH:MM: new deals come from the news feed, without temperature.` Zamiast `blocked` jest tam `unreadable`, gdy Pepper odpowiada, ale bot nie może odczytać strony. Podsumowanie bez słów nie ma nic do pokazania i mówi o tym.

## Struktura Projektu

```
├── bot.py                  # Punkt wejścia, klasa PepperBot
├── cogs/
│   ├── search.py           # /pepper, /pepperhot, /pepper_group, /pepperclean
│   ├── alerts.py           # /pepperwatch, pętla alertów, wiadomości prywatne
│   ├── categories.py       # komendy /category, komendy p cat, podgląd
│   ├── digests.py          # Pętla wysyłająca zaplanowane podsumowania
│   ├── flights.py          # /flynow, p fly
│   ├── notices.py          # Pętla sprawdzająca stan źródeł dla powiadomień właściciela
│   └── text_commands.py    # Router prefixu 'p '
├── utils/
│   ├── config.py           # Stałe i zmienne środowiskowe
│   ├── db.py               # SQLite (aiosqlite, tryb WAL)
│   ├── migrations.py       # Uruchamia migrations/, wersja w PRAGMA user_version, kopia przed przepisaniem danych
│   ├── source.py           # Kanał RSS i strony grup: uprzejme zapytania, stan blokady
│   ├── source_parsers.py   # Parsery kanału i stron (selectolax)
│   ├── deal.py             # Deal
│   ├── alerts.py           # Komendy alertów, które frazy pasują do okazji
│   ├── phrases.py          # Dopasowanie fraz i limity ceny
│   ├── outbox.py           # Dostawy: co wysłane, czeka lub wygasło
│   ├── notices.py          # Powiadomienia właściciela: kiedy pisać i jakie teksty
│   ├── category_manager.py # Sprawdzenia dla komend /category
│   ├── timetable.py        # Kiedy podsumowanie rusza następnym razem, który przebieg jest do wykonania
│   ├── digests.py          # Zaplanowane podsumowania i podsumowanie lotów
│   ├── digest_content.py   # Które okazje pokazuje podsumowanie i jak
│   ├── words.py            # Słowa podsumowań, listy początkowe grup
│   ├── pricing.py          # Parser polskich cen
│   ├── embeds.py           # Wspólne pomocniki embedów
│   ├── views.py            # Paginator okazji (przyciski)
│   ├── channels.py         # Szukanie kanału i typy kanałów do czyszczenia
│   ├── permissions.py      # Sprawdzanie admina i odpowiedzi na błędy komend
│   └── shutdown.py         # Czekanie na działające zadania przy zatrzymaniu
├── migrations/             # Migracje SQL
├── scripts/
│   └── pre-commit.sh       # Hook pre-commit
├── pyproject.toml
└── pepper.service          # Plik jednostki systemd
```

## Uruchomienie jako serwis

```bash
sudo cp pepper.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable pepper
sudo systemctl start pepper

# Logi
journalctl -u pepper -f
```

Baza danych jest ulepszana przy pierwszym starcie. Zanim bot przepisze dane, zapisuje kopię bazy do `pepperbot.before-v3.db` obok niej. Zatrzymanie: `sudo systemctl stop pepper`; bot najpierw kończy wysyłane wiadomości (do około pół minuty).

## Dev

```bash
uv sync --frozen --extra dev --group test
uv run ruff check .           # lint
uv run mypy                   # typy
uv run pytest -q -n 6         # testy
```

Hook pre-commit to `scripts/pre-commit.sh`; jego pierwsza linia mówi, jak go zainstalować:

```bash
printf '#!/bin/sh\nexec sh scripts/pre-commit.sh\n' > .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
```

Hook uruchamia `ruff check .`, `mypy` i `pytest -q -W error -n 6`.
