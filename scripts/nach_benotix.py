"""One-off transfer of classes, pupils and photos into a Benotix backup.

Not part of the application and not meant to be run twice in production: it
reads a *backup* of the Notenverwaltung database (never the live file), adds
the classes, pupils and photos of the active school year to an encrypted
Benotix backup (format 1, Benotix docs/sicherung.md) and writes the result as
a new file. Benotix then restores that file; before restoring, the app keeps
its current state as "vor dem Wiederherstellen", so the step can be undone.

Grades, courses, notes and list numbers are not transferred: Benotix rounds
differently (Benotix E-18) and structures courses differently.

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
import sqlite3
import struct
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field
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


# --- Transfer ---


@dataclass
class Bericht:
    schuljahr_quelle: str = ""
    schuljahr_ziel: str = ""
    klassen_neu: list[str] = field(default_factory=list)
    klassen_vorhanden: list[str] = field(default_factory=list)
    schueler_neu: int = 0
    davon_deaktiviert: int = 0
    uebersprungen: list[str] = field(default_factory=list)
    fotos_unveraendert: int = 0
    fotos_neu_kodiert: list[str] = field(default_factory=list)
    fotos_fehler: list[str] = field(default_factory=list)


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


def _quelle_lesen(nv: sqlite3.Connection):
    try:
        aktive = nv.execute("SELECT id, bezeichnung FROM schuljahr WHERE ist_aktiv = 1").fetchall()
    except sqlite3.DatabaseError as fehler:
        raise Abbruch(f"Die Datei ist keine Datenbank der Notenverwaltung: {fehler}") from fehler
    if len(aktive) != 1:
        raise Abbruch(f"Die Notenverwaltung hat {len(aktive)} aktive Schuljahre statt genau eines.")
    sid, bezeichnung = aktive[0]
    klassen = nv.execute(
        "SELECT id, bezeichnung FROM klasse WHERE schuljahr_id = ? ORDER BY bezeichnung", (sid,)
    ).fetchall()
    schueler = nv.execute(
        "SELECT klasse_id, vorname, nachname, ist_aktiv, arbeitet_digital, foto "
        "FROM schueler WHERE klasse_id IN (SELECT id FROM klasse WHERE schuljahr_id = ?) "
        "ORDER BY id",
        (sid,),
    ).fetchall()
    return bezeichnung, klassen, schueler


def _einfuegen(db: sqlite3.Connection, ziel_schuljahr: int, klassen, schueler, bericht: Bericht) -> None:
    klasse_ziel: dict[int, int] = {}
    klasse_name: dict[int, str] = {}
    for nv_id, bez in klassen:
        name = bez.strip()
        klasse_name[nv_id] = name
        zeile = db.execute(
            "SELECT id FROM klasse WHERE schuljahr_id = ? AND bezeichnung = ?", (ziel_schuljahr, name)
        ).fetchone()
        if zeile:
            klasse_ziel[nv_id] = zeile[0]
            bericht.klassen_vorhanden.append(name)
        else:
            cur = db.execute(
                "INSERT INTO klasse(schuljahr_id, bezeichnung) VALUES (?, ?)", (ziel_schuljahr, name)
            )
            klasse_ziel[nv_id] = cur.lastrowid
            bericht.klassen_neu.append(name)

    # Pupils already in Benotix, read once before inserting: two pupils of the
    # same name in the source are two pupils, not a duplicate.
    schon_da = set(db.execute(
        "SELECT klasse_id, vorname, nachname FROM schueler WHERE papierkorb_seit IS NULL"
    ).fetchall())

    for nv_klasse, vorname, nachname, aktiv, digital, foto in schueler:
        vorname, nachname = vorname.strip(), nachname.strip()
        klasse = klasse_name[nv_klasse]
        name = _anzeigename(vorname, nachname, klasse)
        ziel_klasse = klasse_ziel[nv_klasse]
        if not vorname and not nachname:
            bericht.uebersprungen.append(f"ohne Namen ({klasse})")
            continue
        if (ziel_klasse, vorname, nachname) in schon_da:
            bericht.uebersprungen.append(f"{name}: schon in Benotix")
            continue
        cur = db.execute(
            "INSERT INTO schueler(klasse_id, vorname, nachname, arbeitet_digital, aktiv) "
            "VALUES (?, ?, ?, ?, ?)",
            (ziel_klasse, vorname, nachname, 1 if digital else 0, 1 if aktiv else 0),
        )
        bericht.schueler_neu += 1
        if not aktiv:
            bericht.davon_deaktiviert += 1
        if foto:
            try:
                jpeg, neu_kodiert = foto_umwandeln(bytes(foto))
            except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as fehler:
                bericht.fotos_fehler.append(f"{name}: {fehler}")
                continue
            db.execute("INSERT INTO schueler_foto(schueler_id, jpeg) VALUES (?, ?)", (cur.lastrowid, jpeg))
            if neu_kodiert:
                bericht.fotos_neu_kodiert.append(name)
            else:
                bericht.fotos_unveraendert += 1


def uebertragen(notenverwaltung: Path, sicherung: Path, ziel: Path, passphrase: str,
                schuljahr: str | None = None) -> Bericht:
    """Write ``ziel``: ``sicherung`` plus classes, pupils and photos. Returns the report."""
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
        try:
            bericht.schuljahr_quelle, klassen, schueler = _quelle_lesen(nv)
        finally:
            nv.close()

        db = sqlite3.connect(arbeit, isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            _benotix_pruefen(db, kopf)
            ziel_id, bericht.schuljahr_ziel = _schuljahr_waehlen(db, schuljahr)
            db.execute("BEGIN")
            try:
                _einfuegen(db, ziel_id, klassen, schueler, bericht)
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
    print(f"Klassen neu: {len(b.klassen_neu)} {b.klassen_neu}")
    print(f"Klassen schon vorhanden: {len(b.klassen_vorhanden)} {b.klassen_vorhanden}")
    print(f"Schüler übernommen: {b.schueler_neu}, davon deaktiviert: {b.davon_deaktiviert}")
    print(f"Fotos unverändert: {b.fotos_unveraendert}, neu kodiert: {len(b.fotos_neu_kodiert)}")
    for titel, liste in (
        ("Fotos neu kodiert (auf 512 × 512 zugeschnitten, bitte ansehen)", b.fotos_neu_kodiert),
        ("Fotos NICHT übernommen", b.fotos_fehler),
        ("Schüler übersprungen", b.uebersprungen),
    ):
        if liste:
            print(f"\n{titel}:")
            for eintrag in liste:
                print(f"  {eintrag}")
    print(f"\nGeschrieben: {ziel}")
    print("In Benotix: Einstellungen › Sicherung, aus einer Datei wiederherstellen.")


def main() -> int:
    zerleger = argparse.ArgumentParser(
        description="Überträgt Klassen, Schüler und Fotos des aktiven Schuljahres "
                    "in eine Benotix-Sicherung (einmalig)."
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
