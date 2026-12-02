# Betrieb

Alle Befehle laufen als `root` auf dem TrueNAS (`sudo -i`). Dockge startet und
stoppt nur den Stack; eine Kommandozeile hat es nicht.

Neuaufbau von Grund auf: `inbetriebnahme-truenas.md`.

Vor der Anwendung steht eine Caddy-Pforte mit Passwortabfrage. Passwort
ändern: README, „Zugang & Passwort ändern". Abnahme und Störungssuche der
Pforte: `inbetriebnahme-truenas.md`.

## Sicherung

Läuft nächtlich per Cron:

```
0 2 * * * docker exec notenverwaltung python scripts/backup.py /sicherungen --aufbewahren 31
```

Von Hand anstoßen:

```bash
docker exec notenverwaltung python scripts/backup.py /sicherungen --aufbewahren 31
```

Das Skript verwendet **`VACUUM INTO`**, nie eine Dateikopie, öffnet die Quelle
schreibgeschützt und liest die fertige Kopie zur Prüfung noch einmal. Bei
einem Fehlschlag ist der Rückgabewert ungleich 0, damit Cron es meldet.

> **Warum kein `cp`:** Bei einer Datenbank im WAL-Modus liegen die jüngsten
> Änderungen in der `-wal`-Datei. Eine Kopie nur der `.db` verliert sie — im
> Test kam dabei eine Datei heraus, in der eine Sekunden zuvor geschriebene
> Tabelle vollständig fehlte. Nachgestellt in `tests/test_backup.py`.

Ergebnis sind Dateien `notenverwaltung-JJJJ-MM-TT-HHMMSS.db` in
`/mnt/Daten-Z1/apps/notenverwaltung/sicherungen`. Ältere als die letzten 31
werden entfernt.

Gelegentlich nachsehen, dass dort frische Dateien liegen. Eine Sicherung, die
seit Wochen nicht mehr läuft, merkt sonst niemand.

## Wiederherstellung

**Einmal durchgespielt haben, bevor man sie braucht.** Wer das nicht selbst
gemacht hat, hat keine Sicherung.

```bash
# 1. Stack in Dockge stoppen
# 2. Reste des alten Standes wegräumen -- sie gehören nicht zur Sicherung
rm -f /mnt/Daten-Z1/apps/notenverwaltung/daten/notenverwaltung.db-wal \
      /mnt/Daten-Z1/apps/notenverwaltung/daten/notenverwaltung.db-shm

# 3. Sicherung an ihren Platz kopieren
cp /mnt/Daten-Z1/apps/notenverwaltung/sicherungen/notenverwaltung-JJJJ-MM-TT-HHMMSS.db \
   /mnt/Daten-Z1/apps/notenverwaltung/daten/notenverwaltung.db
chown 1000:1000 /mnt/Daten-Z1/apps/notenverwaltung/daten/notenverwaltung.db

# 4. Stack starten
```

Das `cp` ist hier richtig: Die Sicherung ist eine ruhende Datei und die
Anwendung ist gestoppt. Verboten ist `cp` nur auf die **laufende** Datenbank.

Schritt 2 nicht überspringen. Bleiben `-wal` und `-shm` des alten Standes
liegen, mischt SQLite sie in die wiederhergestellte Datei.

## Testumgebung

Ein zweiter Stack neben dem produktiven, mit eigenem Verzeichnisbaum und
eigenem Tailnet-Namen. Damit lässt sich eine neue Version vollständig
ausprobieren, ohne den laufenden Betrieb oder den echten Datenbestand zu
berühren.

**Der Test bekommt einen eigenen Quellbaum.** Der produktive bleibt auf `main`
und wird nicht auf einen Zweig umgestellt: Er liegt eine Ebene über `daten/`
und `sicherungen/`, und die nächste Version soll von dort aus gebaut werden
können, ohne dass jemand erst den Zweig zurückstellen muss.

Geholt wird über den Deploy Key (`inbetriebnahme-truenas.md`, Schritt 2) —
beim Klonen einmal auf der Kommandozeile, danach steht er in der
`.git/config` des Testbaums:

```bash
ZUGANG="ssh -i /mnt/Daten-Z1/apps/git-zugang/deploy_key -o IdentitiesOnly=yes -o UserKnownHostsFile=/mnt/Daten-Z1/apps/git-zugang/known_hosts"
sudo git -c core.sshCommand="$ZUGANG" clone git@github.com:grisu314-ui/notenverwaltung.git /mnt/Daten-Z1/apps/notenverwaltung-dev
cd /mnt/Daten-Z1/apps/notenverwaltung-dev
sudo git config core.sshCommand "$ZUGANG"
sudo git checkout ZU-TESTENDER-ZWEIG

sudo mkdir -p daten sicherungen tailscale pforte
sudo chown -R 1000:1000 daten sicherungen
# tailscale/ und pforte/ gehören root -- beide Container laufen als root
sudo chmod 700 tailscale pforte

docker build -t notenverwaltung-dev:$(date +%Y-%m-%d) .
```

**Ohne das Zielverzeichnis am Ende legt `git clone` ein eigenes Unterverzeichnis
nach dem Repository-Namen an** (`notenverwaltung/` statt der aktuellen
Arbeitsverzeichnisses) — passiert leicht, wenn eine mehrzeilige Eingabe beim
Einfügen abreißt. Dann liegt auch `caddy/` eine Ebene zu tief, und die
Test-Pforte findet ihr Caddyfile nicht: Docker legt für den fehlenden Pfad
ein leeres Verzeichnis an, und die Pforte startet ohne Konfiguration. Also
entweder richtig klonen oder den `caddy/`-Pfad in der Test-`compose.yaml`
anpassen. `daten/`, `sicherungen/`, `tailscale/` und `pforte/` hängen nicht
vom Quellbaum ab.

Damit sieht der Testbaum genauso aus wie der produktive: Quellbaum in der
Wurzel (mit `caddy/`), `daten/`, `sicherungen/`, `tailscale/` und `pforte/`
darunter. `tailscale/` wird leicht vergessen — es steht als Volume in der `compose.yaml`
und nimmt den Knotenzustand des Sidecars auf.

Die Datenverzeichnisse stehen in `.dockerignore`; das Image enthält nie eine
Datenbank, gleich aus welchem Baum gebaut wird.

### Was gegenüber dem produktiven Stack anders sein muss

Die Compose-Datei des Test-Stacks steht im Quellbaum:
**`docker-compose.truenas-dev.yml`**. In Dockge einen eigenen Stack anlegen
(z. B. `notenverwaltung-dev`) und ihren Inhalt einfügen:

```bash
cat /mnt/Daten-Z1/apps/notenverwaltung-dev/docker-compose.truenas-dev.yml
```

Einen Platzhalter eintragen wie beim produktiven Stack: den Tag des
Test-Images. Die Tailscale- und die Caddy-Version stehen fest und sind
dieselben wie produktiv.

Sie ist die produktive Datei mit genau diesen geänderten Werten, dazu eine
eigene `.env`:


| Stelle | produktiv | Test |
|---|---|---|
| alle Pfade (sechs) | `…/notenverwaltung/…` | `…/notenverwaltung-dev/…` |
| `container_name` (Sidecar) | `notenverwaltung-tailscale` | `notenverwaltung-dev-tailscale` |
| `hostname`, `TS_HOSTNAME` | `notenverwaltung` | `notenverwaltung-dev` |
| `TS_AUTHKEY` in `.env` | der produktive Schlüssel | **eigener** Schlüssel |
| `container_name` (Pforte) | `notenverwaltung-pforte` | `notenverwaltung-dev-pforte` |
| `PFORTE_USER`, `PFORTE_HASH` in `.env` | der produktive Zugang | **eigener** Benutzer und Hash |
| `container_name` (App) | `notenverwaltung` | `notenverwaltung-dev` |
| `image:` | `notenverwaltung:JJJJ-MM-TT` | `notenverwaltung-dev:JJJJ-MM-TT` |

Eine zweite Compose-Datei läuft erfahrungsgemäß auseinander. Deshalb prüft
`tests/test_zugang.py`, dass die Testdatei sich von der produktiven **nur** in
diesen Werten unterscheidet, dass sie keinen produktiven Pfad enthält und dass
`TS_HOSTNAME` auf `notenverwaltung-dev` steht. Eine Änderung an der
produktiven Datei gehört also immer auch in die Testdatei.

> **`TS_HOSTNAME` ist der Name im Tailnet, `hostname` nur der des
> Containers.** Steht bei `TS_HOSTNAME` noch `notenverwaltung`, kollidiert
> der Testknoten mit dem produktiven. Tailscale nennt ihn dann
> `notenverwaltung-1`, und unter `notenverwaltung-dev` antwortet nichts. Wer
> dagegen `http://notenverwaltung:8000` aufruft, landet auf dem
> **produktiven** Stack. Nach der Berichtigung zeigt
> `docker exec notenverwaltung-dev-tailscale tailscale status | head -1` den
> Namen. Bleibt er bei `notenverwaltung-1`, in der Tailscale-Konsole unter
> *Machines → … → Edit machine name* umbenennen.

Unverändert bleiben der Netz-Alias `anwendung` und das Caddyfile: Beide
Stacks sind eigene Compose-Projekte mit eigenem internen Netz, der Alias
kollidiert nicht. Ein eigener Port ist nicht nötig — der Test-Stack hat
seinen eigenen Tailnet-Namen und ist unter `http://notenverwaltung-dev:8000`
erreichbar.

Damit entsteht ein zweiter Tailnet-Knoten; beide sind nebeneinander
erreichbar. **Keine zweite Cron-Sicherung einrichten** — der bestehende
Eintrag zeigt auf die produktiven Pfade, und die Testdaten sind nichts wert.

**Das produktive `daten/` wird in den Test-Stack nie eingehängt.** Solange die
Pfade getrennt sind, kann der Testcontainer den echten Bestand nicht anfassen.

### Womit die Testdatenbank gefüllt wird

Zwei verschiedene Fragen, zwei verschiedene Wege:

*Funktioniert die neue Funktion?* — mit erfundenen Namen und
Platzhalterbildern. Das Skript bricht ab, wenn die Datenbank nicht leer ist.

```bash
docker run --rm \
    -v /mnt/Daten-Z1/apps/notenverwaltung-dev/daten:/daten \
    --entrypoint alembic \
    notenverwaltung-dev:JJJJ-MM-TT upgrade head
docker run --rm \
    -v /mnt/Daten-Z1/apps/notenverwaltung-dev/daten:/daten \
    --entrypoint python \
    notenverwaltung-dev:JJJJ-MM-TT scripts/seed_dev.py
```

*Läuft die Migration auf meinem echten Bestand?* — mit einer Kopie, gezogen
über `scripts/backup.py` (also `VACUUM INTO`, nie `cp`). Danach liegen im
Test-Verzeichnis **echte Namen und Lichtbilder**: dieselbe Behandlung wie
produktiv, und nach dem Probelauf wieder löschen.

```bash
# die jüngste Sicherung heißt notenverwaltung-JJJJ-MM-TT-HHMMSS.db
sudo cp /mnt/Daten-Z1/apps/notenverwaltung/sicherungen/notenverwaltung-JJJJ-MM-TT-HHMMSS.db \
        /mnt/Daten-Z1/apps/notenverwaltung-dev/daten/notenverwaltung.db
sudo chown 1000:1000 /mnt/Daten-Z1/apps/notenverwaltung-dev/daten/notenverwaltung.db
# migrieren wie oben, dann den Test-Stack starten und ansehen
```

Erst wenn das sauber läuft, den nächsten Abschnitt gegen den produktiven
Stack fahren.

## Tailscale- und Caddy-Image aktualisieren

Beide sind festgenagelt: `tailscale/tailscale:v1.102.2` und
`caddy:2.11.4-alpine`. Ein Pull tauscht sie deshalb nie unbemerkt aus. Eine
neue Version kommt so hinein:

1. Die neue Nummer in **allen drei** Compose-Dateien eintragen
   (`docker-compose.truenas.yml`, `docker-compose.truenas-dev.yml`,
   `docker-compose.yml`). `tests/test_zugang.py` schlägt fehl, solange sie
   nicht überall gleich ist.
2. Im **Test-Stack** deployen und die Abnahme der Pforte durchspielen
   (`inbetriebnahme-truenas.md`).
3. Erst dann im produktiven Stack.

Zurück geht es genauso: alte Nummer eintragen, deployen. Die Datenverzeichnisse
berührt keines der beiden Images.

## Neue Version einspielen

**Die Reihenfolge ist nicht beliebig: erst sichern, dann migrieren, dann
starten.** Bei einer Version mit Schemaänderung vorher den vorigen Abschnitt
durchlaufen — einmal in der Testumgebung, gegen eine Kopie.

```bash
# der produktive Quellbaum, auf main
cd /mnt/Daten-Z1/apps/notenverwaltung
git pull
docker build -t notenverwaltung:$(date +%Y-%m-%d) .

# Stack in Dockge stoppen

# Sicherung mit dem ALTEN Image, gegen die unveränderte Datei
docker run --rm \
    -v /mnt/Daten-Z1/apps/notenverwaltung/daten:/daten \
    -v /mnt/Daten-Z1/apps/notenverwaltung/sicherungen:/sicherungen \
    --entrypoint python \
    notenverwaltung:ALTER-TAG scripts/backup.py /sicherungen

# Migration mit dem NEUEN Image
docker run --rm \
    -v /mnt/Daten-Z1/apps/notenverwaltung/daten:/daten \
    --entrypoint alembic \
    notenverwaltung:NEUER-TAG upgrade head

# Tag in der compose.yaml in Dockge ändern, Stack starten
```

**Der Container migriert nie von selbst.** Passt das Schema nicht zum
Programm, startet er nicht und schreibt den Grund ins Protokoll
(`docker logs notenverwaltung`). Das ist beabsichtigt: Eine automatische
Migration würde den produktiven Bestand mit Klarnamen und Lichtbildern
umbauen, ohne dass jemand sie auf einer Kopie durchgespielt hat.

Bei einer Migration, die mehr als eine Spalte hinzufügt, gehört ein Probelauf
dazu: die frische Sicherung an einen anderen Ort kopieren,
`NOTENVERWALTUNG_DB` darauf zeigen lassen, migrieren, ansehen.

### Zurück auf die vorige Version

Ohne Schemaänderung: Tag in der `compose.yaml` zurückstellen, Stack neu
starten. Fertig — deshalb wird mit Datums-Tags gebaut und nicht mit `latest`.

Mit Schemaänderung genügt das nicht: Das alte Programm verweigert den Start
gegen das neue Schema. Dann erst die Sicherung zurückspielen, dann den Tag
zurückstellen.

Alte Images aufräumen, aber nicht zu früh:

```bash
docker images notenverwaltung
docker rmi notenverwaltung:ALTER-TAG
```

## Endgültiges Löschen

Über `/verwaltung` lassen sich ein **Schüler** oder ein **Schuljahr**
vollständig entfernen — die Pflicht aus Abschnitt 11 der Spezifikation.

Zwei Schritte: Eine Bestätigungsseite zählt auf, was verschwindet (Noten,
Fotos, Historieneinträge, Kursteilnahmen, Festsetzungen), und erst eine zweite
Anfrage mit dem eingetippten Namen löscht. Der Vergleich ist tolerant gegen
fehlende Umlautpunkte — geprüft wird die Absicht, nicht die Tippgenauigkeit.

Ins Protokoll gehen nur ID und Anzahlen, **nie der Name**.

**Die Daten verlassen wirklich die Datei.** `DELETE` gibt in SQLite nur Seiten
frei; danach laufen `VACUUM` **und** `PRAGMA wal_checkpoint(TRUNCATE)`. Beides
ist nötig: `VACUUM` allein schreibt die neue Datei im WAL-Modus *durch* die
`-wal`-Datei, in der der alte Inhalt bis zum Checkpoint lesbar bleibt.
Gemessen, nicht angenommen — `tests/test_loeschen.py` legt ein Foto mit
erkennbarer Bytefolge an und sucht danach in den Rohdateien.

**Was das Löschen nicht erreicht: die Sicherungen.** Ein gelöschter Schüler
steht im Stand von gestern Nacht weiterhin drin und verschwindet dort erst,
wenn die 14 aufbewahrten Stände durchgelaufen sind. Die Bestätigungsseite sagt
das. Wer sofortige Löschung braucht, muss die Sicherungsdateien von Hand
entfernen.

Schlägt das Verdichten fehl — realistischer Fall: das Sicherungsskript läuft
gerade —, sind die Zeilen gelöscht, die Bytes aber nicht. Dann steht das so in
der Rückmeldung; nachholen lässt es sich mit `VACUUM;` und
`PRAGMA wal_checkpoint(TRUNCATE);` in `sqlite3` bei gestoppter Anwendung.

## Export

Über `/verwaltung` zwei Downloads, beide über den **gesamten** Datenbestand:
XLSX mit einem Blatt je Kurs, und Markdown. Der Export entsteht im
Arbeitsspeicher, wird direkt ausgeliefert und nirgends abgelegt.

**Er enthält Klarnamen.**

## Übertragung nach Benotix (einmalig)

`scripts/nach_benotix.py` überträgt das **aktive Schuljahr** in eine
Sicherung der App Benotix: Klassen, Schüler mit Foto, „arbeitet digital“ und
Notiz, Kurse mit Teilnahmen, Notengruppen, Leistungen und Noten. Das Skript
ändert weder diese Datenbank noch Benotix selbst. Es schreibt eine neue,
verschlüsselte Datei, die Benotix wiederherstellt.

- Kurse heißen in Benotix „Fach Klasse“ und rechnen **einstufig** mit den
  Gewichten von hier; die Halbjahreswerte bleiben also gleich. Die ganze Note
  folgt der Rundung, die in Benotix für neue Kurse eingestellt ist (Vorgabe
  kaufmännisch); Benotix bildet sie aus dem ungerundeten Wert, nicht wie hier
  aus dem auf eine Stelle gerundeten (Benotix E-18).
- Notengruppen gibt es hier je Halbjahr, in Benotix je Kurs. Gruppen gleichen
  Namens werden eine; haben sie in den Halbjahren verschiedene Gewichte, werden
  es zwei mit „(1. Halbjahr)“ und „(2. Halbjahr)“ im Namen.
- Vor dem Schreiben rechnet das Skript jeden Halbjahreswert aus den Daten
  hier und aus dem Ergebnis nach und bricht bei der kleinsten Abweichung ab.
- Nicht übertragen, im Bericht gezählt: Notizen an Klassen, Kursen,
  Leistungen und Noten, Sitzpläne, der Verlauf der Noten (er beginnt in
  Benotix mit der Übertragung), Listennummern.
- Schüler, die schon in Benotix stehen, werden über Klasse und Namen
  zugeordnet. Das Skript bricht ab, wenn das nicht eindeutig ist (gleicher
  Name zweimal in einer Klasse), wenn es einen Kurs gleichen Namens schon
  gibt oder wenn hier Noten festgesetzt sind.

Fotos, die Benotix so nicht annimmt (nicht genau 512 × 512), werden auf das
mittige Quadrat zugeschnitten und neu kodiert. Der Bericht nennt diese
Schüler; die Fotos danach in Benotix ansehen.

1. Frische Sicherung der Notenverwaltung (Stack läuft):
   `docker exec notenverwaltung python scripts/backup.py /sicherungen --aufbewahren 31`.
   Die neueste `notenverwaltung-*.db` aus
   `/mnt/Daten-Z1/apps/notenverwaltung/sicherungen/` auf den PC holen. Sie
   enthält Klarnamen und Lichtbilder.
2. In Benotix: Schuljahr anlegen, falls noch nicht da; Sicherung in einen
   Ordner einrichten, „Jetzt sichern“. Die neueste `Benotix … .benotix` aus
   dem Ordner auf den PC holen. **Ab jetzt bis Schritt 5 in Benotix nichts
   mehr ändern**: Das Wiederherstellen ersetzt den Stand der App.
3. Auf dem PC (Python 3.11 oder neuer), nur `scripts/nach_benotix.py` wird
   gebraucht. Die beiden Bibliotheken kommen in eine eigene, lokale
   Python-Umgebung (`benotix-venv`), nicht in das Python des Systems; ein
   bloßes `pip install` lehnen neuere Systeme ab. Löschen lässt sich die
   Umgebung danach einfach mit ihrem Ordner.

   Linux und macOS (unter Debian und Ubuntu vorher
   `sudo apt install python3-venv`):

   ```bash
   python3 -m venv benotix-venv
   benotix-venv/bin/python -m pip install Pillow==12.3.0 cryptography==51.0.0
   benotix-venv/bin/python nach_benotix.py notenverwaltung-….db "Benotix ….benotix"
   ```

   Windows (Python von python.org, in PowerShell):

   ```
   py -m venv benotix-venv
   benotix-venv\Scripts\python -m pip install Pillow==12.3.0 cryptography==51.0.0
   benotix-venv\Scripts\python nach_benotix.py notenverwaltung-….db "Benotix ….benotix"
   ```

   Das Skript fragt nach der Passphrase der Benotix-Sicherung. Gibt es in
   Benotix mehrere Schuljahre, mit `--schuljahr "2026/27"` wählen.
4. Bericht lesen. Ergebnis: `Benotix … mit Notenverwaltung.benotix` neben
   der Benotix-Datei. Der entschlüsselte Zwischenstand liegt nur in einem
   temporären Verzeichnis und ist danach gelöscht.
5. Die neue Datei aufs Handy oder in den Sicherungsordner legen, in Benotix
   unter Einstellungen › Sicherung aus dieser Datei wiederherstellen. Die App
   zeigt vorher die Zahl der Klassen und Schüler und sichert den bisherigen
   Stand („vor dem Wiederherstellen“); damit ist der Schritt umkehrbar.
6. In Benotix zwei, drei Kurse mit der Kursübersicht hier vergleichen: Die
   Halbjahreswerte müssen übereinstimmen; Benotix zeigt zwei Nachkommastellen,
   die Notenverwaltung eine.
7. Die Kopie der Notenverwaltungs-Datenbank vom PC löschen.

## Speicherbestätigung — Abnahmetest von Hand

Das stille Verwerfen einer Note bei Verbindungsabbruch ist der gravierendste
denkbare Fehler dieser Anwendung. Die Eingabemaske zeigt „gespeichert" mit
Uhrzeit erst, wenn der Server nach erfolgreichem Schreiben geantwortet hat,
und rendert die Bestätigung aus dem gespeicherten Datensatz, nicht aus der
Anfrage.

**Automatisierte Tests können den entscheidenden Fall nicht prüfen** — was der
Browser bei abgerissener Verbindung anzeigt. Dafür dieser Durchlauf, **nach
jeder Änderung an der Eingabemaske zu wiederholen**:

1. Eingabemaske einer Leistung auf dem Handy öffnen, eine Note auswählen.
   → Die Zeile zeigt „gespeichert" mit Uhrzeit.
2. **Flugmodus einschalten**, bei einem anderen Schüler eine Note auswählen.
   → Die Zeile zeigt „speichert …" und **bekommt keine Bestätigung**.
   Je nach Gerät wird sie sofort rot („NICHT gespeichert – keine Verbindung")
   oder erst nach 15 Sekunden („NICHT gespeichert – keine Antwort").
3. Seite zu verlassen versuchen.
   → Der Browser fragt nach.
4. Flugmodus aus, Seite neu laden.
   → Die erste Note steht da, die zweite nicht — und das war vorher sichtbar.

Ohne Schritt 2 und 3 gilt eine Änderung an der Eingabemaske nicht als
abgenommen.

> **Beide Ausgänge von Schritt 2 sind richtig.** Nicht jedes Gerät meldet den
> Verbindungsverlust: Ein Android-Telefon hält die Anfrage im Flugmodus offen
> und schickt sie nach, sobald das Netz wieder da ist — beobachtet im
> Schulbetrieb. Deshalb steht in `base.html` eine Zeitgrenze von 15 Sekunden;
> danach meldet htmx `htmx:timeout`, und die Zeile wird rot. Der Wert ist so
> gewählt, dass man im Klassenraum die Position wechseln kann, bevor er greift.
>
> Was in **keinem** Fall passieren darf: eine grüne Bestätigung ohne
> Serverantwort. Nur darauf kommt es an. Kommt die Note nach dem Wiedereinschalten
> doch noch an, ist das in Ordnung — sie war vorher nie als gespeichert
> ausgewiesen.

Was Schritt 4 **nicht** beweist: dass die zweite Note dauerhaft verloren ist.
Hält das Gerät die Anfrage offen, wird sie beim Wiederverbinden nachgeholt.
Entscheidend ist allein, dass bis zur Serverantwort nichts als gespeichert
angezeigt wurde.

Fällt JavaScript ganz aus, bleibt jede Zeile ein gewöhnliches Formular mit
Absendeknopf. Auch ein JS-Fehler kann damit keine Note still verschlucken.

### Der Sitzplan hat denselben Weg

Ein verlorener Sitzplatz wiegt weit weniger als eine verlorene Note, die
Bauart ist aber dieselbe: Der Server antwortet mit dem gespeicherten Stand,
und `sitzplan.js` deckt nur ab, was keine Antwort ist. Nach einer Änderung am
Sitzplan derselbe Durchlauf, verkürzt:

1. Einen Schüler auf einen Platz setzen. → Über dem Raster steht
   „gespeichert", der Schüler sitzt dort.
2. **Flugmodus einschalten**, einen weiteren Schüler setzen. → Rote Meldung
   „NICHT gespeichert – keine Verbindung".
3. Flugmodus aus, Seite neu laden. → Der erste sitzt, der zweite nicht.

Ohne JavaScript bleibt jeder Platz ein gewöhnlicher Link und jede Zuweisung
ein Formular mit Absendeknopf.

### Die Schnelleingabe der Mitarbeitsnote

Sie schreibt Noten und bekommt deshalb den vollen Durchlauf — nach jeder
Änderung am Sitzplan zu wiederholen, auf dem Telefon:

1. Sitzplan öffnen, Kurs wählen, „Mitarbeitsnoten". Bei einem Schüler eine
   Note auswählen. → Unter dem Feld steht „✓" mit Uhrzeit, das Feld ist grün
   umrandet.
2. **Flugmodus einschalten**, bei einem anderen Schüler eine Note auswählen.
   → Das Feld zeigt „…" und **bekommt keinen Haken**. Dann wird es rot
   („NICHT gespeichert"), über dem Raster steht der Grund — sofort oder nach
   15 Sekunden, wie in der Serieneingabe.
3. Seite zu verlassen versuchen. → Der Browser fragt nach.
4. Flugmodus aus, Seite neu laden. → Das erste Feld zeigt seine Note, das
   zweite „–" — und das war vorher sichtbar.
5. Beim ersten Schüler „–" wählen. → „✓ gelöscht", nach dem Neuladen „–".

Was in keinem Fall passieren darf: ein Haken ohne Serverantwort. Der Haken und
der Wert im Feld werden vom Server aus dem gespeicherten Datensatz gerendert,
nicht vom Browser gesetzt. Einmal durchgespielt in Chromium mit abgeschaltetem
Netz; auf einem echten Telefon steht der Durchlauf noch aus.

## Störungssuche

| Fehlerbild | Ursache | Abhilfe |
|---|---|---|
| `unable to open database file` | `daten/` gehört nicht UID 1000 | `chown -R 1000:1000 …/daten` |
| Container startet nicht, Protokoll nennt eine ausstehende Migration | neues Image, altes Schema | Migration ausführen, siehe oben |
| Container startet nicht, Protokoll nennt eine fehlende Datenbank | Datei weg oder falscher Pfad | Sicherung zurückspielen |
| Anwendung im Tailnet nicht erreichbar | Sidecar läuft nicht | `docker logs notenverwaltung-tailscale`, siehe Inbetriebnahme |
| Nicht erreichbar, obwohl alle drei Container `Up` zeigen | Sidecar wurde allein neu gestartet | `docker restart notenverwaltung-pforte` |
| `502 Bad Gateway` nach der Passworteingabe | Pforte läuft, Anwendung nicht | `docker logs notenverwaltung` |
| Passwort wird nie angenommen | Hash in der `.env` ohne einfache Anführungszeichen | README, „Zugang & Passwort ändern" |

Protokolle:

```bash
docker logs notenverwaltung --tail 50
docker logs notenverwaltung-pforte --tail 50
docker logs notenverwaltung-tailscale --tail 50
```

## Zurück ohne Pforte

Macht die Pforte Probleme, die sich nicht schnell lösen lassen: die
Compose-Datei in Dockge durch den Stand vor ihrer Einführung ersetzen und
deployen. Die Datenverzeichnisse sind von der Änderung nicht betroffen.

```bash
cd /mnt/Daten-Z1/apps/notenverwaltung
git log --oneline -- docker-compose.truenas.yml   # den Commit vor der Pforte suchen
git show COMMIT:docker-compose.truenas.yml         # diesen Stand in Dockge einfügen
```

Danach ist die Anwendung wieder **ohne Passwort** im Tailnet erreichbar — nur
als Übergang gedacht.
