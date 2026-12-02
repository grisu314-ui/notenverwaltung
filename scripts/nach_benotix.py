"""One-off transfer of the active school year into a Benotix backup.

Not part of the application: it reads a *backup* of the Notenverwaltung
database (never the live file) and adds the classes, pupils, photos, courses,
Notengruppen, Leistungen and grades of the active school year to an encrypted
Benotix backup (format 1, Benotix docs/sicherung.md). The result is written as
a new file. Benotix then restores that file; before restoring, the app keeps
its current state as "vor dem Wiederherstellen", so the step can be undone.

Courses are created single-stage (EINSTUFIG) with the weights of the
Notenverwaltung: Benotix then computes the same unrounded term values; only
the whole grade follows the rounding set in Benotix for new courses. Before
the file is written, the script recomputes every term value from the source
and from the result and stops if a single one differs.

Not transferred, counted in the report: notes on courses, classes,
Leistungen and single grades (Benotix has no field for them), seating plans,
the grade history and list numbers. Fixed grades (Notenueberschreibung) stop
the transfer; the Notenverwaltung has no way to enter them.

Runs standalone on a PC with Python 3.11 or newer; it imports nothing from
the application, so this one file is enough. Its two libraries go into a
virtual environment of their own, not into the system Python (Linux, macOS;
on Windows see docs/betrieb.md):

    python3 -m venv benotix-venv
    benotix-venv/bin/python -m pip install Pillow==12.3.0 cryptography==51.0.0
    benotix-venv/bin/python nach_benotix.py notenverwaltung-JJJJ-MM-TT-HHMMSS.db \\
        "Benotix JJJJ-MM-TT HH-MM-SS.benotix"

The passphrase is asked for interactively and never taken from the command
line, so it does not end up in the shell history. The decrypted database
exists only in a temporary directory that is removed at the end.
"""


from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import io
import os
import re
import sqlite3
import struct
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from PIL import Image, ImageOps, UnidentifiedImageError

# --- Benotix backup format 1 (Benotix docs/sicherung.md, sicherung/Kopf.kt) ---

MAGIE = b"BENOTIX"
FORMAT = 1
# Magic, format, iterations, salt, base nonce, time, schema version, plaintext
# length, check value: 7 + 1 + 4 + 16 + 12 + 8 + 4 + 8 + 16 = 76 bytes.
KOPF = struct.Struct(">7sBI16s12sQIQ16s")
ABSCHNITT = 1_048_576
TAG = 16
ITERATIONEN_ERLAUBT = range(100_000, 10_000_001)
PRUEFTEXT = b"Benotix Passphrase"

# Benotix schema versions this script was checked against. A newer schema may
# attach rules to a pupil that this script does not know about.
GEPRUEFTE_SCHEMAVERSIONEN = {7}

# --- Benotix photo rules (Benotix shared/.../bild/Jpeg.kt) ---

FOTO_PIXEL = 512
MAX_FOTO_BYTES = 300_000
# JFIF (APP0), colour profile (APP2), Adobe (APP14), tables and frame. Exif,
# XMP, IPTC and comments are metadata and refused.
FOTO_ERLAUBT = {0xE0, 0xE2, 0xEE, 0xDB, 0xC4, 0xDD, 0xC0, 0xC1, 0xC2}
FOTO_BILDKOPF = {0xC0, 0xC1, 0xC2}
FOTO_QUALITAET = 85


class Abbruch(Exception):
    """Stops the transfer with a German message; nothing has been written."""


class FalschePassphrase(Abbruch):
    def __init__(self) -> None:
        super().__init__("Die Passphrase passt nicht zu dieser Sicherung.")


@dataclass(frozen=True)
class Kopf:
    iterationen: int
    salz: bytes
    nonce: bytes
    zeit: int
    schemaversion: int
    klartextlaenge: int
    pruefwert: bytes

    @property
    def abschnitte(self) -> int:
        return max(1, -(-self.klartextlaenge // ABSCHNITT))

    @property
    def dateilaenge(self) -> int:
        return KOPF.size + self.klartextlaenge + TAG * self.abschnitte

    def bytes(self) -> bytes:
        return KOPF.pack(
            MAGIE, FORMAT, self.iterationen, self.salz, self.nonce, self.zeit,
            self.schemaversion, self.klartextlaenge, self.pruefwert,
        )

    def abschnitt_nonce(self, i: int) -> bytes:
        ende = int.from_bytes(self.nonce[8:], "big") ^ i
        return self.nonce[:8] + ende.to_bytes(4, "big")

    def abschnitt_daten(self, i: int) -> bytes:
        return self.bytes() + i.to_bytes(4, "big")


def schluessel_ableiten(passphrase: str, salz: bytes, iterationen: int) -> bytes:
    """PBKDF2-HMAC-SHA256, 32 bytes, over the trimmed passphrase in NFC as UTF-8."""
    normal = unicodedata.normalize("NFC", passphrase.strip(" \t\n\r"))
    return hashlib.pbkdf2_hmac("sha256", normal.encode("utf-8"), salz, iterationen, 32)


def pruefwert(schluessel: bytes) -> bytes:
    return hmac.new(schluessel, PRUEFTEXT, hashlib.sha256).digest()[:16]


def kopf_lesen(datei: Path) -> Kopf:
    with datei.open("rb") as ein:
        roh = ein.read(KOPF.size)
    if roh[: len(MAGIE)] != MAGIE:
        raise Abbruch(f"{datei.name} ist keine Benotix-Sicherung.")
    if len(roh) < KOPF.size:
        raise Abbruch(f"{datei.name} ist beschädigt: der Kopf ist unvollständig.")
    _, form, it, salz, nonce, zeit, version, laenge, pruef = KOPF.unpack(roh)
    if form != FORMAT:
        raise Abbruch(f"{datei.name} hat Format {form}; dieses Skript kennt nur Format 1.")
    if it not in ITERATIONEN_ERLAUBT or version < 1:
        raise Abbruch(f"{datei.name} ist beschädigt: der Kopf ist ungültig.")
    kopf = Kopf(it, salz, nonce, zeit, version, laenge, pruef)
    if datei.stat().st_size != kopf.dateilaenge:
        raise Abbruch(f"{datei.name} ist abgeschnitten oder verlängert worden.")
    return kopf


def entschluesseln(quelle: Path, ziel: Path, *, passphrase: str | None = None,
                   schluessel: bytes | None = None) -> tuple[Kopf, bytes]:
    """Decrypt ``quelle`` into ``ziel``; returns header and key.

    ``ziel`` is removed on any failure, so no partial plaintext stays behind.
    """
    kopf = kopf_lesen(quelle)
    if schluessel is None:
        schluessel = schluessel_ableiten(passphrase or "", kopf.salz, kopf.iterationen)
    if not hmac.compare_digest(pruefwert(schluessel), kopf.pruefwert):
        raise FalschePassphrase()
    aes = AESGCM(schluessel)
    try:
        with quelle.open("rb") as ein, ziel.open("xb") as aus:
            ein.seek(KOPF.size)
            rest = kopf.klartextlaenge
            for i in range(kopf.abschnitte):
                laenge = min(rest, ABSCHNITT)
                rest -= laenge
                block = ein.read(laenge + TAG)
                try:
                    aus.write(aes.decrypt(kopf.abschnitt_nonce(i), block, kopf.abschnitt_daten(i)))
                except InvalidTag as fehler:
                    raise Abbruch(
                        f"{quelle.name} ist beschädigt: Abschnitt {i} lässt sich nicht entschlüsseln."
                    ) from fehler
    except BaseException:
        ziel.unlink(missing_ok=True)
        raise
    return kopf, schluessel


def verschluesseln(quelle: Path, ziel: Path, *, schluessel: bytes, salz: bytes,
                   iterationen: int, zeit: int, schemaversion: int) -> Kopf:
    """Encrypt the SQLite file ``quelle`` into the new file ``ziel`` (format 1)."""
    kopf = Kopf(iterationen, salz, os.urandom(12), zeit, schemaversion,
                quelle.stat().st_size, pruefwert(schluessel))
    aes = AESGCM(schluessel)
    with quelle.open("rb") as ein, ziel.open("xb") as aus:
        aus.write(kopf.bytes())
        for i in range(kopf.abschnitte):
            block = ein.read(ABSCHNITT)
            aus.write(aes.encrypt(kopf.abschnitt_nonce(i), block, kopf.abschnitt_daten(i)))
        if ein.read(1):
            raise Abbruch("Die Datenbank hat sich beim Verschlüsseln verändert.")
    return kopf


# --- Photos ---


def foto_passt(jpeg: bytes) -> bool:
    """Whether Benotix accepts ``jpeg``: 512 x 512, no metadata (Jpeg.kt, fotoPruefen)."""
    if not 4 <= len(jpeg) <= MAX_FOTO_BYTES or jpeg[0] != 0xFF or jpeg[1] != 0xD8:
        return False
    i = 2
    groesse = None
    while i + 4 <= len(jpeg):
        if jpeg[i] != 0xFF:
            return False
        marke = jpeg[i + 1]
        if marke == 0xFF:
            i += 1
            continue
        laenge = (jpeg[i + 2] << 8) | jpeg[i + 3]
        if laenge < 2 or i + 2 + laenge > len(jpeg):
            return False
        if marke == 0xDA:
            return groesse == (FOTO_PIXEL, FOTO_PIXEL)
        if marke not in FOTO_ERLAUBT:
            return False
        if marke in FOTO_BILDKOPF:
            if laenge < 7:
                return False
            groesse = ((jpeg[i + 5] << 8) | jpeg[i + 6], (jpeg[i + 7] << 8) | jpeg[i + 8])
        i += 2 + laenge
    return False


def foto_umwandeln(roh: bytes) -> tuple[bytes, bool]:
    """Return a photo Benotix accepts and whether it had to be re-encoded.

    A photo that already fits is kept byte for byte. Any other is cut to the
    centred square and scaled to 512 x 512; a non-square photo therefore
    loses its edges.
    """
    if foto_passt(roh):
        return roh, False
    with Image.open(io.BytesIO(roh)) as bild:
        bild = ImageOps.exif_transpose(bild) or bild
        quadrat = ImageOps.fit(bild.convert("RGB"), (FOTO_PIXEL, FOTO_PIXEL),
                               Image.Resampling.LANCZOS)
    aus = io.BytesIO()
    quadrat.save(aus, format="JPEG", quality=FOTO_QUALITAET, optimize=True)
    neu = aus.getvalue()
    if not foto_passt(neu):
        raise ValueError("neu kodiertes Foto entspricht nicht den Regeln von Benotix")
    return neu, True



# --- Benotix rules its services check and its schema does not ---
# (Benotix service/Verwaltung.kt, Notendienst.kt, Notizen.kt, text/Namen.kt)

MAX_LAENGE = 80
MAX_NOTIZ = 4000
MAX_GEWICHT_HUNDERTSTEL = 100_000  # 1000
# The sixteen values of a grade with Tendenz, 1+ = 0,7 to 6 = 6,0, in
# hundredths; identical in both programs.
NOTENWERTE = {70, 100, 130, 170, 200, 230, 270, 300, 330, 370, 400, 430, 470, 500, 530, 600}
WERT_NICHT_ERBRACHT = 600
STATUS = {"gewertet": "GEWERTET", "nicht_gewertet": "NICHT_GEWERTET",
          "nicht_erbracht": "NICHT_ERBRACHT"}
RUNDUNGEN = {"KAUFMAENNISCH", "ZUR_BESSEREN_NOTE"}
VORGABE_RUNDUNG = "KAUFMAENNISCH"
DATUM = re.compile(r"[0-9]{4}-[01][0-9]-[0-3][0-9]\Z")


def bereinigt(text: str) -> str:
    """As Benotix stores a name: trimmed, runs of spaces made one, control characters dropped."""
    aus: list[str] = []
    leerzeichen = False
    for zeichen in text:
        if zeichen.isspace() or zeichen == " ":
            leerzeichen = bool(aus)
        elif unicodedata.category(zeichen) == "Cc":
            continue
        else:
            if leerzeichen:
                aus.append(" ")
            leerzeichen = False
            aus.append(zeichen)
    return "".join(aus)


def _gleich(text: str) -> str:
    """Key under which Benotix treats two labels as the same (Verwaltung.kt, gleich)."""
    return bereinigt(text).lower()


def _hundertstel(text: str | None) -> int | None:
    """A decimal stored as text by the Notenverwaltung, in exact hundredths, or None."""
    if text is None:
        return None
    wert = Decimal(text) * 100
    if wert != wert.to_integral_value():
        raise ValueError(text)
    return int(wert)


def _millisekunden(zeitpunkt: str) -> int:
    """A naive UTC timestamp of the Notenverwaltung as milliseconds since 1970."""
    return int(datetime.fromisoformat(zeitpunkt).replace(tzinfo=timezone.utc).timestamp() * 1000)


@dataclass
class Bericht:
    schuljahr_quelle: str = ""
    schuljahr_ziel: str = ""
    rundung: str = ""
    klassen_neu: list[str] = field(default_factory=list)
    klassen_vorhanden: list[str] = field(default_factory=list)
    schueler_neu: int = 0
    davon_deaktiviert: int = 0
    schueler_vorhanden: int = 0
    uebersprungen: list[str] = field(default_factory=list)
    fotos_unveraendert: int = 0
    fotos_neu_kodiert: list[str] = field(default_factory=list)
    fotos_fehler: list[str] = field(default_factory=list)
    notizen: int = 0
    kurse: list[str] = field(default_factory=list)
    teilnahmen: int = 0
    gruppen: int = 0
    gruppen_getrennt: list[str] = field(default_factory=list)
    leistungen: int = 0
    noten: int = 0
    halbjahreswerte_geprueft: int = 0
    nicht_uebernommen: dict[str, int] = field(default_factory=dict)


@dataclass
class _Quelle:
    schuljahr: str
    klassen: list
    schueler: list
    kurse: list
    teilnahmen: list
    gruppen: list
    leistungen: list
    noten: list
    sitzplaene: int


def _anzeigename(vorname: str, nachname: str, klasse: str) -> str:
    return f"{nachname}, {vorname} ({klasse})"


def _spalten(db: sqlite3.Connection, tabelle: str) -> set[str]:
    return {zeile[0] for zeile in db.execute("SELECT name FROM pragma_table_info(?)", (tabelle,))}


def _benotix_pruefen(db: sqlite3.Connection, kopf: Kopf) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != kopf.schemaversion:
        raise Abbruch(
            f"Die Sicherung ist widersprüchlich: Kopf nennt Schemaversion {kopf.schemaversion}, "
            f"die Datenbank {version}."
        )
    if version not in GEPRUEFTE_SCHEMAVERSIONEN:
        raise Abbruch(
            f"Die Sicherung hat Benotix-Schemaversion {version}; geprüft ist dieses Skript nur "
            f"mit {sorted(GEPRUEFTE_SCHEMAVERSIONEN)}."
        )
    erwartet = {
        "schuljahr": {"id", "bezeichnung"},
        "klasse": {"id", "schuljahr_id", "bezeichnung"},
        "schueler": {"id", "klasse_id", "vorname", "nachname", "arbeitet_digital",
                     "aktiv", "papierkorb_seit"},
        "schueler_foto": {"schueler_id", "jpeg"},
        "notiz": {"schueler_id", "kurs_id", "datum", "text", "zeitpunkt"},
        "kurs": {"id", "schuljahr_id", "bezeichnung", "notensystem", "rechenweise", "rundung",
                 "anteil_halbjahr_1_hundertstel", "anteil_halbjahr_2_hundertstel",
                 "mit_jahresnote", "aktiv", "nicht_erbracht", "papierkorb_seit"},
        "kursteilnahme": {"kurs_id", "schueler_id", "aktiv"},
        "notengruppe": {"id", "kurs_id", "bezeichnung", "gewicht_hundertstel",
                        "anteil_hundertstel", "position"},
        "leistung": {"id", "notengruppe_id", "halbjahr", "bezeichnung", "datum",
                     "gewicht_hundertstel", "aktiv", "gesperrt", "papierkorb_seit"},
        "note": {"leistung_id", "schueler_id", "status", "wert_hundertstel",
                 "punkte_hundertstel", "grund", "geaendert_am"},
        "einstellung": {"schluessel", "wert"},
    }
    for tabelle, spalten in erwartet.items():
        if not spalten <= _spalten(db, tabelle):
            raise Abbruch(f"Die Tabelle {tabelle} der Sicherung sieht anders aus als erwartet.")


def _schuljahr_waehlen(db: sqlite3.Connection, gewuenscht: str | None) -> tuple[int, str]:
    vorhanden = db.execute("SELECT id, bezeichnung FROM schuljahr ORDER BY id").fetchall()
    if gewuenscht is not None:
        for sid, bez in vorhanden:
            if bez == gewuenscht:
                return sid, bez
        namen = ", ".join(b for _, b in vorhanden) or "keines"
        raise Abbruch(f"In Benotix gibt es kein Schuljahr „{gewuenscht}“ (vorhanden: {namen}).")
    if not vorhanden:
        raise Abbruch("In der Sicherung gibt es noch kein Schuljahr. Bitte erst in Benotix anlegen.")
    if len(vorhanden) > 1:
        namen = ", ".join(f"„{b}“" for _, b in vorhanden)
        raise Abbruch(f"Die Sicherung hat mehrere Schuljahre ({namen}); bitte mit --schuljahr wählen.")
    return vorhanden[0]


def _rundung(db: sqlite3.Connection) -> str:
    """The rounding Benotix gives new courses (Einstellungen › „Neue Kurse“)."""
    zeile = db.execute("SELECT wert FROM einstellung WHERE schluessel = 'kurs_rundung'").fetchone()
    return zeile[0] if zeile and zeile[0] in RUNDUNGEN else VORGABE_RUNDUNG


def _quelle_lesen(nv: sqlite3.Connection) -> _Quelle:
    try:
        aktive = nv.execute("SELECT id, bezeichnung FROM schuljahr WHERE ist_aktiv = 1").fetchall()
    except sqlite3.DatabaseError as fehler:
        raise Abbruch(f"Die Datei ist keine Datenbank der Notenverwaltung: {fehler}") from fehler
    if len(aktive) != 1:
        raise Abbruch(f"Die Notenverwaltung hat {len(aktive)} aktive Schuljahre statt genau eines.")
    sid, bezeichnung = aktive[0]
    im_jahr = "JOIN klasse k ON k.id = ku.klasse_id WHERE k.schuljahr_id = ?"

    def alle(sql: str) -> list:
        return nv.execute(sql, (sid,)).fetchall()

    festgesetzt = alle(f"SELECT count(*) FROM notenueberschreibung u JOIN kurs ku ON ku.id = u.kurs_id {im_jahr}")
    if festgesetzt[0][0]:
        raise Abbruch(
            f"Die Notenverwaltung enthält {festgesetzt[0][0]} festgesetzte Noten. Das Skript "
            "überträgt sie noch nicht; bitte melden, dann wird es ergänzt."
        )
    fremde_halbjahre = alle(
        "SELECT count(*) FROM notengruppe g JOIN halbjahr h ON h.id = g.halbjahr_id "
        f"JOIN kurs ku ON ku.id = g.kurs_id {im_jahr} AND h.schuljahr_id <> k.schuljahr_id"
    )
    if fremde_halbjahre[0][0]:
        raise Abbruch("Die Notenverwaltung hat Notengruppen in einem Halbjahr eines anderen Schuljahres.")

    return _Quelle(
        schuljahr=bezeichnung,
        klassen=alle("SELECT id, bezeichnung, notiz FROM klasse WHERE schuljahr_id = ? ORDER BY bezeichnung"),
        schueler=alle(
            "SELECT s.id, s.klasse_id, s.vorname, s.nachname, s.ist_aktiv, s.arbeitet_digital, "
            "s.foto, s.notiz FROM schueler s JOIN klasse k ON k.id = s.klasse_id "
            "WHERE k.schuljahr_id = ? ORDER BY s.id"
        ),
        kurse=alle(
            "SELECT ku.id, ku.klasse_id, ku.fach, ku.notiz, ku.gewicht_halbjahr_1, "
            f"ku.gewicht_halbjahr_2 FROM kurs ku {im_jahr} ORDER BY k.bezeichnung, ku.fach, ku.id"
        ),
        teilnahmen=alle(f"SELECT t.kurs_id, t.schueler_id, t.ist_aktiv FROM kursteilnahme t "
                        f"JOIN kurs ku ON ku.id = t.kurs_id {im_jahr}"),
        gruppen=alle(
            "SELECT g.id, g.kurs_id, h.nummer, g.bezeichnung, g.gewicht, g.reihenfolge "
            "FROM notengruppe g JOIN halbjahr h ON h.id = g.halbjahr_id "
            f"JOIN kurs ku ON ku.id = g.kurs_id {im_jahr} ORDER BY g.kurs_id, h.nummer, g.reihenfolge, g.id"
        ),
        leistungen=alle(
            "SELECT l.id, l.notengruppe_id, l.bezeichnung, l.datum, l.gewicht, l.notiz "
            "FROM leistung l JOIN notengruppe g ON g.id = l.notengruppe_id "
            f"JOIN kurs ku ON ku.id = g.kurs_id {im_jahr} ORDER BY l.datum, l.id"
        ),
        noten=alle(
            "SELECT n.id, n.leistung_id, n.schueler_id, n.notenwert, n.status, n.notiz, n.geaendert_am "
            "FROM note n JOIN leistung l ON l.id = n.leistung_id "
            "JOIN notengruppe g ON g.id = l.notengruppe_id "
            f"JOIN kurs ku ON ku.id = g.kurs_id {im_jahr} ORDER BY n.id"
        ),
        sitzplaene=alle("SELECT count(*) FROM sitzplan sp JOIN klasse k ON k.id = sp.klasse_id "
                        "WHERE k.schuljahr_id = ?")[0][0],
    )


class _Plan:
    """Everything to write, worked out and checked before the first write."""

    def __init__(self) -> None:
        self.fehler: list[str] = []

    def laenge(self, text: str, was: str) -> None:
        if not text:
            self.fehler.append(f"{was}: leer")
        elif len(text) > MAX_LAENGE:
            self.fehler.append(f"{was}: länger als {MAX_LAENGE} Zeichen")

    def gewicht(self, text: str, was: str, *, null_erlaubt: bool = True) -> int:
        try:
            wert = _hundertstel(text)
        except (ValueError, ArithmeticError):
            self.fehler.append(f"{was}: Gewicht {text} hat mehr als zwei Nachkommastellen")
            return 0
        if wert is None or wert < 0 or wert > MAX_GEWICHT_HUNDERTSTEL or (wert == 0 and not null_erlaubt):
            self.fehler.append(f"{was}: Gewicht {text} liegt außerhalb dessen, was Benotix annimmt")
            return 0
        return wert


def _gruppen_planen(plan: _Plan, kursname: str, gruppen: list, bericht: Bericht) -> list[dict]:
    """Benotix groups of one course from the per-term groups of the Notenverwaltung.

    Groups of the same name become one if their weight is the same in every
    term; otherwise one group per term, named with the term, so that no grade
    changes its weight.
    """
    nach_name: dict[str, list] = {}
    for g in gruppen:
        nach_name.setdefault(_gleich(g["bezeichnung"]), []).append(g)
    geplant = []
    for gleiche in nach_name.values():
        name = bereinigt(gleiche[0]["bezeichnung"])
        rang = min(g["reihenfolge"] for g in gleiche)
        gewichte = {plan.gewicht(g["gewicht"], f"{kursname}, Gruppe {name}") for g in gleiche}
        halbjahre = [g["nummer"] for g in gleiche]
        if len(gewichte) == 1 and len(set(halbjahre)) == len(halbjahre):
            geplant.append({"name": name, "gewicht": gewichte.pop(), "rang": (rang, 0),
                            "nv": [g["id"] for g in gleiche]})
            continue
        bericht.gruppen_getrennt.append(f"{kursname}: {name}")
        for g in gleiche:
            geplant.append({
                "name": f"{bereinigt(g['bezeichnung'])} ({g['nummer']}. Halbjahr)",
                "gewicht": plan.gewicht(g["gewicht"], f"{kursname}, Gruppe {name}"),
                "rang": (rang, g["nummer"]), "nv": [g["id"]],
            })
    geplant.sort(key=lambda g: (g["rang"], _gleich(g["name"])))
    schluessel = [_gleich(g["name"]) for g in geplant]
    if len(set(schluessel)) != len(schluessel):
        plan.fehler.append(f"{kursname}: Gruppennamen, die Benotix nicht unterscheidet")
    for g in geplant:
        plan.laenge(g["name"], f"{kursname}, Gruppe {g['name']}")
    return geplant


def _halbjahreswerte(eintraege) -> dict:
    """Term values of the single-stage calculation, exact: key -> Fraction.

    ``eintraege`` yields (key, value or None, weight); None does not count.
    A key where nothing counts has no value, as in both programs.
    """
    summen: dict = {}
    for schluessel, wert, gewicht in eintraege:
        if wert is None:
            continue
        z, n = summen.get(schluessel, (Fraction(0), Fraction(0)))
        summen[schluessel] = (z + wert * gewicht, n + gewicht)
    return {k: z / n for k, (z, n) in summen.items() if n != 0}


def _uebertragen_in(db: sqlite3.Connection, q: _Quelle, ziel_schuljahr: int,
                    bericht: Bericht, heute: str, jetzt_ms: int) -> None:
    plan = _Plan()
    bericht.schuljahr_quelle = q.schuljahr
    bericht.rundung = _rundung(db)

    # Classes: an existing one with the same label is used.
    vorhandene_klassen = {
        _gleich(bez): kid for kid, bez in
        db.execute("SELECT id, bezeichnung FROM klasse WHERE schuljahr_id = ?", (ziel_schuljahr,))
    }
    klasse_name = {}
    for k in q.klassen:
        name = bereinigt(k["bezeichnung"])
        plan.laenge(name, f"Klasse {name}")
        klasse_name[k["id"]] = name
    if len({_gleich(n) for n in klasse_name.values()}) != len(klasse_name):
        plan.fehler.append("Klassennamen, die Benotix nicht unterscheidet")

    # Pupils: an existing one is found by class and name; ambiguity stops.
    vorhanden: dict[tuple, list[int]] = {}
    for sid, kbez, vor, nach in db.execute(
        "SELECT s.id, k.bezeichnung, s.vorname, s.nachname FROM schueler s "
        "JOIN klasse k ON k.id = s.klasse_id WHERE k.schuljahr_id = ? AND s.papierkorb_seit IS NULL "
        "ORDER BY s.id", (ziel_schuljahr,)
    ):
        vorhanden.setdefault((_gleich(kbez), _gleich(vor), _gleich(nach)), []).append(sid)
    nv_schluessel: dict[int, tuple] = {}
    anzahl_nv: dict[tuple, int] = {}
    for s in q.schueler:
        schluessel = (_gleich(klasse_name[s["klasse_id"]]), _gleich(s["vorname"]), _gleich(s["nachname"]))
        nv_schluessel[s["id"]] = schluessel
        anzahl_nv[schluessel] = anzahl_nv.get(schluessel, 0) + 1
    mit_daten = {t["schueler_id"] for t in q.teilnahmen} | {n["schueler_id"] for n in q.noten}
    schueler_ziel: dict[int, int] = {}  # Notenverwaltung id -> existing Benotix id
    neue_schueler = []
    for s in q.schueler:
        vor, nach = bereinigt(s["vorname"]), bereinigt(s["nachname"])
        name = _anzeigename(vor, nach, klasse_name[s["klasse_id"]])
        if not vor and not nach:
            if s["id"] in mit_daten:
                plan.fehler.append(f"Schüler ohne Namen in {klasse_name[s['klasse_id']]} hat Noten oder Kurse")
            else:
                bericht.uebersprungen.append(f"ohne Namen ({klasse_name[s['klasse_id']]})")
            continue
        if len(vor) > MAX_LAENGE or len(nach) > MAX_LAENGE:
            plan.fehler.append(f"{name}: Name länger als {MAX_LAENGE} Zeichen")
        treffer = vorhanden.get(nv_schluessel[s["id"]], [])
        if not treffer:
            neue_schueler.append((s, vor, nach, name))
        elif len(treffer) == 1 and anzahl_nv[nv_schluessel[s["id"]]] == 1:
            schueler_ziel[s["id"]] = treffer[0]
        else:
            plan.fehler.append(f"{name}: in Benotix nicht eindeutig zuzuordnen (gleicher Name)")
        notiz = (s["notiz"] or "").strip()
        if len(notiz) > MAX_NOTIZ:
            plan.fehler.append(f"{name}: Notiz länger als {MAX_NOTIZ} Zeichen")

    # Courses.
    vorhandene_kurse = {
        _gleich(bez) for (bez,) in db.execute(
            "SELECT bezeichnung FROM kurs WHERE schuljahr_id = ? AND papierkorb_seit IS NULL",
            (ziel_schuljahr,))
    }
    gruppen_je_kurs: dict[int, list] = {}
    for g in q.gruppen:
        gruppen_je_kurs.setdefault(g["kurs_id"], []).append(g)
    kurse_geplant = []
    for ku in q.kurse:
        name = bereinigt(f"{ku['fach']} {klasse_name[ku['klasse_id']]}")
        plan.laenge(name, f"Kurs {name}")
        if _gleich(name) in vorhandene_kurse:
            plan.fehler.append(f"Kurs {name}: gibt es in Benotix schon")
        vorhandene_kurse.add(_gleich(name))
        anteil_1 = plan.gewicht(ku["gewicht_halbjahr_1"], f"{name}, Halbjahr 1")
        anteil_2 = plan.gewicht(ku["gewicht_halbjahr_2"], f"{name}, Halbjahr 2")
        if anteil_1 + anteil_2 == 0:
            plan.fehler.append(f"{name}: beide Halbjahre ohne Anteil")
        gruppen = _gruppen_planen(plan, name, gruppen_je_kurs.get(ku["id"], []), bericht)
        kurse_geplant.append((ku, name, anteil_1, anteil_2, gruppen))

    gruppe_halbjahr = {g["id"]: g["nummer"] for g in q.gruppen}
    gruppe_gewicht = {g["id"]: g["gewicht"] for g in q.gruppen}
    gruppe_kurs = {g["id"]: g["kurs_id"] for g in q.gruppen}
    leistung = {}
    for l in q.leistungen:
        name = bereinigt(l["bezeichnung"])
        plan.laenge(name, f"Leistung {name}")
        if not DATUM.match(l["datum"] or ""):
            plan.fehler.append(f"Leistung {name}: Datum {l['datum']} ungültig")
        leistung[l["id"]] = {
            "name": name, "datum": l["datum"], "halbjahr": gruppe_halbjahr[l["notengruppe_id"]],
            "gewicht": plan.gewicht(l["gewicht"], f"Leistung {name}"),
            "gruppe": l["notengruppe_id"], "kurs": gruppe_kurs[l["notengruppe_id"]],
            "gewicht_text": l["gewicht"],
        }

    teilnahme = {(t["kurs_id"], t["schueler_id"]) for t in q.teilnahmen}
    noten = []
    for n in q.noten:
        was = f"Note {n['id']}"
        status = STATUS.get(n["status"])
        try:
            wert = _hundertstel(n["notenwert"])
        except (ValueError, ArithmeticError):
            wert = -1
        if status is None:
            plan.fehler.append(f"{was}: unbekannter Status {n['status']}")
        elif wert is not None and wert not in NOTENWERTE:
            plan.fehler.append(f"{was}: Wert {n['notenwert']} ist keiner der sechzehn Notenwerte")
        elif status == "GEWERTET" and wert is None:
            plan.fehler.append(f"{was}: gewertet ohne Wert")
        elif status == "NICHT_ERBRACHT" and wert is not None:
            plan.fehler.append(f"{was}: nicht erbracht mit gespeichertem Wert")
        if (leistung[n["leistung_id"]]["kurs"], n["schueler_id"]) not in teilnahme:
            plan.fehler.append(f"{was}: Schüler nimmt am Kurs nicht teil")
        noten.append((n, status, wert))

    if plan.fehler:
        raise Abbruch("Die Daten passen so nicht nach Benotix:\n  " + "\n  ".join(plan.fehler))

    # --- Writing: everything checked, one transaction (opened by the caller). ---
    klasse_ziel = {}
    for k in q.klassen:
        name = klasse_name[k["id"]]
        if _gleich(name) in vorhandene_klassen:
            klasse_ziel[k["id"]] = vorhandene_klassen[_gleich(name)]
            bericht.klassen_vorhanden.append(name)
        else:
            klasse_ziel[k["id"]] = db.execute(
                "INSERT INTO klasse(schuljahr_id, bezeichnung) VALUES (?, ?)", (ziel_schuljahr, name)
            ).lastrowid
            vorhandene_klassen[_gleich(name)] = klasse_ziel[k["id"]]
            bericht.klassen_neu.append(name)
        if k["notiz"] and k["notiz"].strip():
            bericht.nicht_uebernommen["Notizen an Klassen"] = bericht.nicht_uebernommen.get("Notizen an Klassen", 0) + 1

    bericht.schueler_vorhanden = len(schueler_ziel)
    for s, vor, nach, name in neue_schueler:
        sid = db.execute(
            "INSERT INTO schueler(klasse_id, vorname, nachname, arbeitet_digital, aktiv) VALUES (?, ?, ?, ?, ?)",
            (klasse_ziel[s["klasse_id"]], vor, nach, 1 if s["arbeitet_digital"] else 0,
             1 if s["ist_aktiv"] else 0),
        ).lastrowid
        schueler_ziel[s["id"]] = sid
        bericht.schueler_neu += 1
        if not s["ist_aktiv"]:
            bericht.davon_deaktiviert += 1
        if s["foto"]:
            try:
                jpeg, neu_kodiert = foto_umwandeln(bytes(s["foto"]))
            except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as fehler:
                bericht.fotos_fehler.append(f"{name}: {fehler}")
            else:
                db.execute("INSERT INTO schueler_foto(schueler_id, jpeg) VALUES (?, ?)", (sid, jpeg))
                if neu_kodiert:
                    bericht.fotos_neu_kodiert.append(name)
                else:
                    bericht.fotos_unveraendert += 1

    for s in q.schueler:
        notiz = (s["notiz"] or "").strip()
        if not notiz or s["id"] not in schueler_ziel:
            continue
        ziel = schueler_ziel[s["id"]]
        schon = db.execute("SELECT 1 FROM notiz WHERE schueler_id = ? AND text = ?", (ziel, notiz)).fetchone()
        if not schon:
            db.execute("INSERT INTO notiz(schueler_id, kurs_id, datum, text, zeitpunkt) VALUES (?, NULL, ?, ?, ?)",
                       (ziel, heute, notiz, jetzt_ms))
            bericht.notizen += 1

    kurs_ziel = {}
    gruppe_ziel = {}
    for ku, name, anteil_1, anteil_2, gruppen in kurse_geplant:
        kid = db.execute(
            "INSERT INTO kurs(schuljahr_id, bezeichnung, notensystem, rechenweise, rundung, "
            "anteil_halbjahr_1_hundertstel, anteil_halbjahr_2_hundertstel, mit_jahresnote, aktiv, "
            "nicht_erbracht) VALUES (?, ?, 'NOTEN', 'EINSTUFIG', ?, ?, ?, 1, 1, 'SCHLECHTESTE')",
            (ziel_schuljahr, name, bericht.rundung, anteil_1, anteil_2),
        ).lastrowid
        kurs_ziel[ku["id"]] = kid
        bericht.kurse.append(name)
        if ku["notiz"] and ku["notiz"].strip():
            bericht.nicht_uebernommen["Notizen an Kursen"] = bericht.nicht_uebernommen.get("Notizen an Kursen", 0) + 1
        for position, g in enumerate(gruppen):
            # The share for the two-stage calculation is unused while the
            # course is single-stage; it starts equal to the weight.
            gid = db.execute(
                "INSERT INTO notengruppe(kurs_id, bezeichnung, gewicht_hundertstel, anteil_hundertstel, "
                "position) VALUES (?, ?, ?, ?, ?)", (kid, g["name"], g["gewicht"], g["gewicht"], position),
            ).lastrowid
            for nv_id in g["nv"]:
                gruppe_ziel[nv_id] = gid
            bericht.gruppen += 1

    for t in q.teilnahmen:
        db.execute("INSERT INTO kursteilnahme(kurs_id, schueler_id, aktiv) VALUES (?, ?, ?)",
                   (kurs_ziel[t["kurs_id"]], schueler_ziel[t["schueler_id"]], 1 if t["ist_aktiv"] else 0))
        bericht.teilnahmen += 1

    leistung_ziel = {}
    for l in q.leistungen:
        p = leistung[l["id"]]
        leistung_ziel[l["id"]] = db.execute(
            "INSERT INTO leistung(notengruppe_id, halbjahr, bezeichnung, datum, gewicht_hundertstel) "
            "VALUES (?, ?, ?, ?, ?)", (gruppe_ziel[p["gruppe"]], p["halbjahr"], p["name"], p["datum"], p["gewicht"]),
        ).lastrowid
        bericht.leistungen += 1
        if l["notiz"] and l["notiz"].strip():
            bericht.nicht_uebernommen["Notizen an Leistungen"] = bericht.nicht_uebernommen.get("Notizen an Leistungen", 0) + 1

    for n, status, wert in noten:
        db.execute(
            "INSERT INTO note(leistung_id, schueler_id, status, wert_hundertstel, punkte_hundertstel, grund, "
            "geaendert_am) VALUES (?, ?, ?, ?, NULL, 'EINGABE', ?)",
            (leistung_ziel[n["leistung_id"]], schueler_ziel[n["schueler_id"]], status, wert,
             _millisekunden(n["geaendert_am"])),
        )
        bericht.noten += 1
        if n["notiz"] and n["notiz"].strip():
            bericht.nicht_uebernommen["Notizen an Noten"] = bericht.nicht_uebernommen.get("Notizen an Noten", 0) + 1
    if q.sitzplaene:
        bericht.nicht_uebernommen["Sitzpläne"] = q.sitzplaene

    # --- Proof: every term value, computed from the source and from what was written. ---
    def quelle():
        for n, status, wert in noten:
            l = leistung[n["leistung_id"]]
            beitrag = None if status == "NICHT_GEWERTET" else (
                Fraction(WERT_NICHT_ERBRACHT, 100) if status == "NICHT_ERBRACHT" else Fraction(wert, 100))
            gewicht = Fraction(Decimal(gruppe_gewicht[l["gruppe"]])) * Fraction(Decimal(l["gewicht_text"]))
            yield (kurs_ziel[l["kurs"]], schueler_ziel[n["schueler_id"]], l["halbjahr"]), beitrag, gewicht

    def ziel():
        neue = list(kurs_ziel.values())
        platz = ", ".join("?" * len(neue))
        for kid, sid, hj, status, wert, gg, lg in db.execute(
            "SELECT g.kurs_id, n.schueler_id, l.halbjahr, n.status, n.wert_hundertstel, "
            "g.gewicht_hundertstel, l.gewicht_hundertstel FROM note n "
            "JOIN leistung l ON l.id = n.leistung_id JOIN notengruppe g ON g.id = l.notengruppe_id "
            f"WHERE g.kurs_id IN ({platz}) AND l.aktiv = 1 AND l.papierkorb_seit IS NULL", neue,
        ):
            beitrag = None if status == "NICHT_GEWERTET" else (
                Fraction(WERT_NICHT_ERBRACHT, 100) if status == "NICHT_ERBRACHT" else Fraction(wert, 100))
            yield (kid, sid, hj), beitrag, Fraction(gg, 100) * Fraction(lg, 100)

    vorher = _halbjahreswerte(quelle())
    nachher = _halbjahreswerte(ziel()) if kurs_ziel else {}
    if vorher != nachher:
        abweichend = len(set(vorher.items()) ^ set(nachher.items()))
        raise Abbruch(f"Selbstprüfung: {abweichend} Halbjahreswerte weichen nach der Übertragung ab.")
    bericht.halbjahreswerte_geprueft = len(vorher)


def uebertragen(notenverwaltung: Path, sicherung: Path, ziel: Path, passphrase: str,
                schuljahr: str | None = None) -> Bericht:
    """Write ``ziel``: ``sicherung`` plus the active school year. Returns the report."""
    if ziel.exists():
        raise Abbruch(f"{ziel} gibt es bereits; es wird nichts überschrieben.")
    if not notenverwaltung.is_file():
        raise Abbruch(f"{notenverwaltung} gibt es nicht.")
    bericht = Bericht()
    with tempfile.TemporaryDirectory(prefix="nach-benotix-") as tmp:
        arbeit = Path(tmp) / "arbeit.db"
        fertig = Path(tmp) / "fertig.db"
        kopf, schluessel = entschluesseln(sicherung, arbeit, passphrase=passphrase)

        nv = sqlite3.connect(notenverwaltung.resolve().as_uri() + "?mode=ro", uri=True)
        nv.row_factory = sqlite3.Row
        try:
            quelle = _quelle_lesen(nv)
        finally:
            nv.close()

        db = sqlite3.connect(arbeit, isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            _benotix_pruefen(db, kopf)
            ziel_id, bericht.schuljahr_ziel = _schuljahr_waehlen(db, schuljahr)
            db.execute("BEGIN")
            try:
                _uebertragen_in(db, quelle, ziel_id, bericht, date.today().isoformat(),
                                int(time.time() * 1000))
                if db.execute("PRAGMA foreign_key_check").fetchall():
                    raise Abbruch("Nach dem Einfügen gibt es verwaiste Datensätze.")
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            ergebnis = db.execute("PRAGMA integrity_check").fetchone()[0]
            if ergebnis != "ok":
                raise Abbruch(f"Die ergänzte Datenbank ist nicht in Ordnung: {ergebnis}")
            # A fresh single file, as Benotix writes its own backups.
            db.execute("VACUUM INTO ?", (str(fertig),))
        finally:
            db.close()

        teil = ziel.with_name(ziel.name + ".teil")
        try:
            verschluesseln(fertig, teil, schluessel=schluessel, salz=kopf.salz,
                           iterationen=kopf.iterationen, zeit=int(time.time() * 1000),
                           schemaversion=kopf.schemaversion)
            # Read back what was written before calling it done.
            probe = Path(tmp) / "probe.db"
            entschluesseln(teil, probe, schluessel=schluessel)
            if probe.read_bytes() != fertig.read_bytes():
                raise Abbruch("Die geschriebene Datei lässt sich nicht fehlerfrei zurücklesen.")
            os.replace(teil, ziel)
        finally:
            teil.unlink(missing_ok=True)
    return bericht


def bericht_ausgeben(b: Bericht, ziel: Path) -> None:
    print(f"Schuljahr Notenverwaltung „{b.schuljahr_quelle}“ → Benotix „{b.schuljahr_ziel}“")
    print(f"Klassen neu: {len(b.klassen_neu)}, schon vorhanden: {len(b.klassen_vorhanden)}")
    print(f"Schüler neu: {b.schueler_neu} (davon deaktiviert: {b.davon_deaktiviert}), "
          f"schon vorhanden und zugeordnet: {b.schueler_vorhanden}")
    print(f"Fotos unverändert: {b.fotos_unveraendert}, neu kodiert: {len(b.fotos_neu_kodiert)}")
    print(f"Schülernotizen: {b.notizen}")
    print(f"Kurse: {len(b.kurse)} (einstufig, Rundung {b.rundung}), Teilnahmen: {b.teilnahmen}, "
          f"Notengruppen: {b.gruppen}, Leistungen: {b.leistungen}, Noten: {b.noten}")
    print(f"Selbstprüfung: {b.halbjahreswerte_geprueft} Halbjahreswerte vor und nach der Übertragung gleich")
    for titel, liste in (
        ("Kurse", b.kurse),
        ("Gruppen je Halbjahr getrennt (unterschiedliches Gewicht)", b.gruppen_getrennt),
        ("Fotos neu kodiert (auf 512 × 512 zugeschnitten, bitte ansehen)", b.fotos_neu_kodiert),
        ("Fotos NICHT übernommen", b.fotos_fehler),
        ("Schüler übersprungen", b.uebersprungen),
        ("Nicht übernommen", [f"{k}: {v}" for k, v in b.nicht_uebernommen.items()]),
    ):
        if liste:
            print(f"\n{titel}:")
            for eintrag in liste:
                print(f"  {eintrag}")
    print(f"\nGeschrieben: {ziel}")
    print("In Benotix: Einstellungen › Sicherung, aus einer Datei wiederherstellen.")


def main() -> int:
    zerleger = argparse.ArgumentParser(
        description="Überträgt Klassen, Schüler, Fotos, Kurse und Noten des aktiven "
                    "Schuljahres in eine Benotix-Sicherung (einmalig)."
    )
    zerleger.add_argument("notenverwaltung", type=Path,
                          help="Sicherung der Notenverwaltung (notenverwaltung-….db)")
    zerleger.add_argument("sicherung", type=Path, help="Benotix-Sicherung (….benotix)")
    zerleger.add_argument("--ziel", type=Path,
                          help="neue Datei (Vorgabe: neben der Sicherung, „… mit Notenverwaltung.benotix“)")
    zerleger.add_argument("--schuljahr", help="Schuljahr in Benotix, wenn es mehrere gibt")
    argumente = zerleger.parse_args()

    ziel = argumente.ziel or argumente.sicherung.with_name(
        f"{argumente.sicherung.stem} mit Notenverwaltung.benotix")
    passphrase = getpass.getpass("Passphrase der Benotix-Sicherung: ")
    try:
        bericht = uebertragen(argumente.notenverwaltung, argumente.sicherung, ziel,
                              passphrase, argumente.schuljahr)
    except Abbruch as fehler:
        print(f"Abgebrochen, nichts geschrieben: {fehler}", file=sys.stderr)
        return 1
    bericht_ausgeben(bericht, ziel)
    return 0


if __name__ == "__main__":
    sys.exit(main())
