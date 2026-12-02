"""One-off transfer into a Benotix backup (scripts/nach_benotix.py).

Invented names and generated placeholder images only. The Benotix tables are
copied from Benotix schema version 7 (shared/.../db/Schuljahr.sq), restricted
to the four tables the script writes.
"""

import io
import sqlite3
import struct
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

from app.db.models import Klasse, Schueler, Schuljahr
from scripts import nach_benotix as nb
from scripts.backup import sichere

PASSPHRASE = "Pässwort für Tests"
ITERATIONEN = 100_000  # the smallest Benotix accepts; keeps the tests fast

BENOTIX_V7 = """
CREATE TABLE schuljahr (
    id INTEGER PRIMARY KEY,
    bezeichnung TEXT NOT NULL UNIQUE CHECK (length(trim(bezeichnung)) > 0),
    aktuelles_halbjahr INTEGER NOT NULL DEFAULT 1 CHECK (aktuelles_halbjahr IN (1, 2))
);
CREATE TABLE klasse (
    id INTEGER PRIMARY KEY,
    schuljahr_id INTEGER NOT NULL REFERENCES schuljahr(id),
    bezeichnung TEXT NOT NULL CHECK (length(trim(bezeichnung)) > 0),
    UNIQUE (schuljahr_id, bezeichnung)
);
CREATE TABLE schueler (
    id INTEGER PRIMARY KEY,
    klasse_id INTEGER NOT NULL REFERENCES klasse(id),
    vorname TEXT NOT NULL,
    nachname TEXT NOT NULL,
    arbeitet_digital INTEGER NOT NULL DEFAULT 0 CHECK (arbeitet_digital IN (0, 1)),
    aktiv INTEGER NOT NULL DEFAULT 1 CHECK (aktiv IN (0, 1)),
    papierkorb_seit INTEGER,
    CHECK (length(trim(vorname)) > 0 OR length(trim(nachname)) > 0)
);
CREATE TABLE schueler_foto (
    schueler_id INTEGER PRIMARY KEY REFERENCES schueler(id) ON DELETE CASCADE,
    jpeg BLOB NOT NULL
);
"""


def jpeg(breite: int, hoehe: int, **optionen) -> bytes:
    aus = io.BytesIO()
    Image.new("RGB", (breite, hoehe), (120, 160, 200)).save(aus, format="JPEG", **optionen)
    return aus.getvalue()


def groesse(daten: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(daten)) as bild:
        return bild.size


def verschluesselt(klartext: Path, ziel: Path, schemaversion: int = 7) -> Path:
    salz = bytes(range(16))
    schluessel = nb.schluessel_ableiten(PASSPHRASE, salz, ITERATIONEN)
    nb.verschluesseln(klartext, ziel, schluessel=schluessel, salz=salz,
                      iterationen=ITERATIONEN, zeit=1_790_000_000_000,
                      schemaversion=schemaversion)
    return ziel


def benotix_sicherung(tmp_path: Path, *, schuljahre=("2026/27",), version: int = 7) -> Path:
    """A Benotix backup with one existing class and pupil in the first school year."""
    klartext = tmp_path / "benotix-klartext.db"
    db = sqlite3.connect(klartext)
    db.executescript(BENOTIX_V7)
    for bez in schuljahre:
        db.execute("INSERT INTO schuljahr(bezeichnung) VALUES (?)", (bez,))
    db.execute("INSERT INTO klasse(schuljahr_id, bezeichnung) VALUES (1, 'BFS 1a')")
    db.execute("INSERT INTO schueler(klasse_id, vorname, nachname) VALUES (1, 'Ömer', 'Ärger')")
    db.execute(f"PRAGMA user_version = {version}")
    db.commit()
    db.close()
    return verschluesselt(klartext, tmp_path / "Benotix 2026-12-02 10-00-00.benotix", version)


@pytest.fixture
def notenverwaltung(session, db_url, tmp_path) -> Path:
    """A backup of the Notenverwaltung, as the nightly job writes it."""
    aktiv = Schuljahr(bezeichnung="2026/27", beginn=date(2026, 8, 1), ende=date(2027, 7, 31),
                      ist_aktiv=True)
    alt = Schuljahr(bezeichnung="2025/26", beginn=date(2025, 8, 1), ende=date(2026, 7, 31),
                    ist_aktiv=False)
    bfs = Klasse(schuljahr=aktiv, bezeichnung="BFS 1a")
    hbf = Klasse(schuljahr=aktiv, bezeichnung="HBF 2")
    session.add_all([
        aktiv, alt, bfs, hbf, Klasse(schuljahr=aktiv, bezeichnung="Leer 9"),
        Klasse(schuljahr=alt, bezeichnung="Alt 1"),
        Schueler(klasse=bfs, vorname="Ömer", nachname="Ärger"),
        Schueler(klasse=bfs, vorname="Zoë", nachname="Straßer", foto=jpeg(512, 512, quality=80),
                 arbeitet_digital=True),
        Schueler(klasse=hbf, vorname="Lia", nachname="Quer", foto=jpeg(300, 400)),
        Schueler(klasse=hbf, vorname="Jan", nachname="Exif",
                 foto=jpeg(512, 512, exif=Image.Exif().tobytes())),
        Schueler(klasse=hbf, vorname="Kai", nachname="Kaputt", foto=b"\xff\xd8kein Bild"),
        Schueler(klasse=hbf, vorname="Tim", nachname="Weg", ist_aktiv=False),
        Schueler(klasse=hbf, vorname="Tim", nachname="Weg"),
    ])
    session.commit()
    quelle = Path(db_url.replace("sqlite+pysqlite:///", ""))
    return sichere(quelle, tmp_path / "sicherungen")


def lesen(datei: Path, tmp_path: Path) -> sqlite3.Connection:
    klar = tmp_path / f"gelesen-{datei.stem}.db"
    nb.entschluesseln(datei, klar, passphrase=PASSPHRASE)
    return sqlite3.connect(klar)


# --- Format ---


def test_kopf_liegt_an_den_dokumentierten_stellen(tmp_path):
    klar = tmp_path / "klar.bin"
    klar.write_bytes(b"x" * 10)
    datei = verschluesselt(klar, tmp_path / "s.benotix", schemaversion=7)
    roh = datei.read_bytes()

    assert roh[0:7] == b"BENOTIX" and roh[7] == 1
    assert struct.unpack(">I", roh[8:12])[0] == ITERATIONEN
    assert roh[12:28] == bytes(range(16))
    assert struct.unpack(">Q", roh[40:48])[0] == 1_790_000_000_000
    assert struct.unpack(">I", roh[48:52])[0] == 7
    assert struct.unpack(">Q", roh[52:60])[0] == 10
    assert len(roh) == 76 + 10 + 16 * 1


def test_mehrere_abschnitte_hin_und_zurueck(tmp_path):
    klar = tmp_path / "klar.bin"
    inhalt = bytes(range(256)) * (5 * 4096 + 3)  # a little over 5 MiB
    klar.write_bytes(inhalt)
    datei = verschluesselt(klar, tmp_path / "s.benotix")

    assert datei.stat().st_size == 76 + len(inhalt) + 16 * 6
    nb.entschluesseln(datei, tmp_path / "zurueck.bin", passphrase=PASSPHRASE)
    assert (tmp_path / "zurueck.bin").read_bytes() == inhalt


def test_leere_datei_hat_einen_abschnitt(tmp_path):
    klar = tmp_path / "leer.bin"
    klar.write_bytes(b"")
    datei = verschluesselt(klar, tmp_path / "s.benotix")
    assert datei.stat().st_size == 76 + 16
    nb.entschluesseln(datei, tmp_path / "zurueck.bin", passphrase=PASSPHRASE)
    assert (tmp_path / "zurueck.bin").read_bytes() == b""


def test_passphrase_wird_wie_in_benotix_normalisiert(tmp_path):
    klar = tmp_path / "klar.bin"
    klar.write_bytes(b"abc")
    datei = verschluesselt(klar, tmp_path / "s.benotix")
    # Same text with spaces and newline around it and "ä"/"ü" decomposed (NFD).
    anders = " \tPässwort für Tests\r\n"
    nb.entschluesseln(datei, tmp_path / "zurueck.bin", passphrase=anders)
    assert (tmp_path / "zurueck.bin").read_bytes() == b"abc"


def test_falsche_passphrase_hinterlaesst_nichts(tmp_path):
    klar = tmp_path / "klar.bin"
    klar.write_bytes(b"abc")
    datei = verschluesselt(klar, tmp_path / "s.benotix")
    with pytest.raises(nb.FalschePassphrase):
        nb.entschluesseln(datei, tmp_path / "zurueck.bin", passphrase="falsch falsch")
    assert not (tmp_path / "zurueck.bin").exists()


def test_veraenderter_abschnitt_scheitert_und_hinterlaesst_nichts(tmp_path):
    klar = tmp_path / "klar.bin"
    klar.write_bytes(b"a" * 2_000_000)
    datei = verschluesselt(klar, tmp_path / "s.benotix")
    roh = bytearray(datei.read_bytes())
    roh[76 + 1_500_000] ^= 1
    datei.write_bytes(bytes(roh))
    with pytest.raises(nb.Abbruch, match="Abschnitt 1"):
        nb.entschluesseln(datei, tmp_path / "zurueck.bin", passphrase=PASSPHRASE)
    assert not (tmp_path / "zurueck.bin").exists()


def test_abgeschnittene_datei_wird_vor_der_passphrase_erkannt(tmp_path):
    klar = tmp_path / "klar.bin"
    klar.write_bytes(b"abc")
    datei = verschluesselt(klar, tmp_path / "s.benotix")
    datei.write_bytes(datei.read_bytes()[:-1])
    with pytest.raises(nb.Abbruch, match="abgeschnitten"):
        nb.kopf_lesen(datei)


# --- Photos ---


def test_foto_regeln_wie_in_benotix():
    assert nb.foto_passt(jpeg(512, 512))
    assert not nb.foto_passt(jpeg(511, 512))
    assert not nb.foto_passt(jpeg(512, 512, exif=Image.Exif().tobytes()))
    assert not nb.foto_passt(b"\x89PNG\r\n")


def test_passendes_foto_bleibt_byteweise_gleich():
    original = jpeg(512, 512, quality=80)
    assert nb.foto_umwandeln(original) == (original, False)


def test_anderes_foto_wird_quadratisch_neu_kodiert():
    neu, kodiert = nb.foto_umwandeln(jpeg(300, 400))
    assert kodiert and nb.foto_passt(neu) and groesse(neu) == (512, 512)


# --- Transfer ---


def test_uebertragung(notenverwaltung, tmp_path):
    sicherung = benotix_sicherung(tmp_path)
    ziel = tmp_path / "ergebnis.benotix"

    bericht = nb.uebertragen(notenverwaltung, sicherung, ziel, PASSPHRASE)

    assert bericht.schuljahr_quelle == "2026/27" and bericht.schuljahr_ziel == "2026/27"
    assert bericht.klassen_vorhanden == ["BFS 1a"]
    assert bericht.klassen_neu == ["HBF 2", "Leer 9"]
    assert bericht.uebersprungen == ["Ärger, Ömer (BFS 1a): schon in Benotix"]
    # Both "Tim Weg" are pupils of their own, one of them deactivated.
    assert bericht.schueler_neu == 6 and bericht.davon_deaktiviert == 1
    assert bericht.fotos_unveraendert == 1
    assert bericht.fotos_neu_kodiert == ["Quer, Lia (HBF 2)", "Exif, Jan (HBF 2)"]
    assert len(bericht.fotos_fehler) == 1 and bericht.fotos_fehler[0].startswith("Kaputt, Kai")

    kopf = nb.kopf_lesen(ziel)
    assert kopf.schemaversion == 7 and kopf.iterationen == ITERATIONEN
    db = lesen(ziel, tmp_path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 7
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("SELECT bezeichnung FROM klasse ORDER BY id").fetchall() == [
        ("BFS 1a",), ("HBF 2",), ("Leer 9",)]
    zeilen = db.execute(
        "SELECT k.bezeichnung, s.nachname, s.vorname, s.aktiv, s.arbeitet_digital, "
        "f.jpeg IS NOT NULL FROM schueler s JOIN klasse k ON k.id = s.klasse_id "
        "LEFT JOIN schueler_foto f ON f.schueler_id = s.id ORDER BY s.id"
    ).fetchall()
    assert zeilen == [
        ("BFS 1a", "Ärger", "Ömer", 1, 0, 0),  # was there before, untouched
        ("BFS 1a", "Straßer", "Zoë", 1, 1, 1),
        ("HBF 2", "Quer", "Lia", 1, 0, 1),
        ("HBF 2", "Exif", "Jan", 1, 0, 1),
        ("HBF 2", "Kaputt", "Kai", 1, 0, 0),
        ("HBF 2", "Weg", "Tim", 0, 0, 0),
        ("HBF 2", "Weg", "Tim", 1, 0, 0),
    ]
    for (daten,) in db.execute("SELECT jpeg FROM schueler_foto"):
        assert nb.foto_passt(daten)
    # Nothing from the inactive school year.
    assert db.execute("SELECT count(*) FROM klasse WHERE bezeichnung = 'Alt 1'").fetchone()[0] == 0
    assert not list(tmp_path.glob("*.teil"))


def test_zweiter_lauf_auf_dem_ergebnis_uebernimmt_niemanden_doppelt(notenverwaltung, tmp_path):
    erstes = tmp_path / "eins.benotix"
    nb.uebertragen(notenverwaltung, benotix_sicherung(tmp_path), erstes, PASSPHRASE)
    bericht = nb.uebertragen(notenverwaltung, erstes, tmp_path / "zwei.benotix", PASSPHRASE)
    assert bericht.schueler_neu == 0
    assert bericht.klassen_neu == []


def test_vorhandenes_ziel_wird_nicht_ueberschrieben(notenverwaltung, tmp_path):
    sicherung = benotix_sicherung(tmp_path)
    ziel = tmp_path / "ergebnis.benotix"
    ziel.write_bytes(b"bleibt")
    with pytest.raises(nb.Abbruch, match="gibt es bereits"):
        nb.uebertragen(notenverwaltung, sicherung, ziel, PASSPHRASE)
    assert ziel.read_bytes() == b"bleibt"


def test_falsche_passphrase_schreibt_nichts(notenverwaltung, tmp_path):
    sicherung = benotix_sicherung(tmp_path)
    ziel = tmp_path / "ergebnis.benotix"
    with pytest.raises(nb.FalschePassphrase):
        nb.uebertragen(notenverwaltung, sicherung, ziel, "falsch falsch")
    assert not ziel.exists()


def test_unbekannte_schemaversion_bricht_ab(notenverwaltung, tmp_path):
    sicherung = benotix_sicherung(tmp_path, version=8)
    ziel = tmp_path / "ergebnis.benotix"
    with pytest.raises(nb.Abbruch, match="Schemaversion 8"):
        nb.uebertragen(notenverwaltung, sicherung, ziel, PASSPHRASE)
    assert not ziel.exists()


def test_mehrere_schuljahre_verlangen_eine_wahl(notenverwaltung, tmp_path):
    sicherung = benotix_sicherung(tmp_path, schuljahre=("2025/26", "2026/2027"))
    with pytest.raises(nb.Abbruch, match="mehrere Schuljahre"):
        nb.uebertragen(notenverwaltung, sicherung, tmp_path / "a.benotix", PASSPHRASE)
    with pytest.raises(nb.Abbruch, match="kein Schuljahr „2026/27“"):
        nb.uebertragen(notenverwaltung, sicherung, tmp_path / "b.benotix", PASSPHRASE, "2026/27")

    bericht = nb.uebertragen(notenverwaltung, sicherung, tmp_path / "c.benotix", PASSPHRASE,
                             "2026/2027")
    assert bericht.schuljahr_ziel == "2026/2027"
    # In the chosen year "BFS 1a" does not exist yet, so the existing pupil of
    # the other year is no duplicate.
    assert bericht.klassen_neu == ["BFS 1a", "HBF 2", "Leer 9"]
    assert bericht.uebersprungen == []
