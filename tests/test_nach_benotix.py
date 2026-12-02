"""One-off transfer into a Benotix backup (scripts/nach_benotix.py).

Invented names and generated placeholder images only. The Benotix tables
come from tests/benotix_v7.sql, copied from Benotix schema version 7 with
their triggers, so the triggers check what the script writes.
"""

import io
import sqlite3
import struct
from datetime import date
from decimal import ROUND_HALF_DOWN, Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.db.models import (
    Halbjahr,
    Klasse,
    Kurs,
    Kursteilnahme,
    Leistung,
    Note,
    Notengruppe,
    Notenueberschreibung,
    Schueler,
    Schuljahr,
)
from app.services.calculation import halbjahresergebnis
from scripts import nach_benotix as nb
from scripts.backup import sichere

PASSPHRASE = "Pässwort für Tests"
ITERATIONEN = 100_000  # the smallest Benotix accepts; keeps the tests fast
BENOTIX_V7 = (Path(__file__).parent / "benotix_v7.sql").read_text(encoding="utf-8")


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


def benotix_sicherung(tmp_path: Path, *, schuljahre=("2026/27",), version: int = 7,
                      zusatz: str = "") -> Path:
    """A Benotix backup with class BFS 1a and pupil Ömer Ärger in the first school year."""
    klartext = tmp_path / "benotix-klartext.db"
    db = sqlite3.connect(klartext)
    db.executescript(BENOTIX_V7)
    for bez in schuljahre:
        db.execute("INSERT INTO schuljahr(bezeichnung) VALUES (?)", (bez,))
    db.execute("INSERT INTO klasse(schuljahr_id, bezeichnung) VALUES (1, 'BFS 1a')")
    db.execute("INSERT INTO schueler(klasse_id, vorname, nachname) VALUES (1, 'Ömer', 'Ärger')")
    db.executescript(zusatz)
    db.execute(f"PRAGMA user_version = {version}")
    db.commit()
    db.close()
    return verschluesselt(klartext, tmp_path / "Benotix 2026-12-02 10-00-00.benotix", version)


@pytest.fixture
def nv(session) -> SimpleNamespace:
    """The Notenverwaltung: two classes, two courses, grades of every kind."""
    aktiv = Schuljahr(bezeichnung="2026/27", beginn=date(2026, 8, 1), ende=date(2027, 7, 31),
                      ist_aktiv=True)
    h1 = Halbjahr(schuljahr=aktiv, nummer=1, beginn=date(2026, 8, 1), ende=date(2027, 1, 31))
    h2 = Halbjahr(schuljahr=aktiv, nummer=2, beginn=date(2027, 2, 1), ende=date(2027, 7, 31))
    alt = Schuljahr(bezeichnung="2025/26", beginn=date(2025, 8, 1), ende=date(2026, 7, 31),
                    ist_aktiv=False)
    bfs = Klasse(schuljahr=aktiv, bezeichnung="BFS 1a", notiz="Klassennotiz")
    hbf = Klasse(schuljahr=aktiv, bezeichnung="HBF 2")
    oemer = Schueler(klasse=bfs, vorname="Ömer", nachname="Ärger")
    zoe = Schueler(klasse=bfs, vorname="Zoë", nachname="Straßer", foto=jpeg(512, 512, quality=80),
                   arbeitet_digital=True, notiz="Sitzt vorne.")
    lia = Schueler(klasse=hbf, vorname="Lia", nachname="Quer", foto=jpeg(300, 400))
    jan = Schueler(klasse=hbf, vorname="Jan", nachname="Exif",
                   foto=jpeg(512, 512, exif=Image.Exif().tobytes()))
    kai = Schueler(klasse=hbf, vorname="Kai", nachname="Kaputt", foto=b"\xff\xd8kein Bild")
    tim_alt = Schueler(klasse=hbf, vorname="Tim", nachname="Weg", ist_aktiv=False)
    tim = Schueler(klasse=hbf, vorname="Tim", nachname="Weg")
    session.add_all([aktiv, alt, Klasse(schuljahr=aktiv, bezeichnung="Leer 9"),
                     Klasse(schuljahr=alt, bezeichnung="Alt 1"),
                     oemer, zoe, lia, jan, kai, tim_alt, tim])

    # Deutsch: Mitarbeit weighs 3 in term 1 and 5 in term 2, so it is split.
    deutsch = Kurs(klasse=bfs, fach="Deutsch", notiz="Kursnotiz")
    session.add(deutsch)
    for s in (oemer, zoe):
        session.add(Kursteilnahme(kurs=deutsch, schueler=s))
    gruppen = {}
    for hj, gewichte in ((h1, ("70", "30", "3")), (h2, ("70", "30", "5"))):
        for rang, (name, gewicht) in enumerate(zip(("Klassenarbeit", "Kleiner Nachweis", "Mitarbeit"), gewichte)):
            gruppen[hj.nummer, name] = Notengruppe(kurs=deutsch, halbjahr=hj, bezeichnung=name,
                                                   gewicht=Decimal(gewicht), reihenfolge=rang)
            session.add(gruppen[hj.nummer, name])

    def leistung(hj, gruppe, name, tag, gewicht="1", notiz=None):
        neu = Leistung(notengruppe=gruppen[hj, gruppe], bezeichnung=name, datum=tag,
                       gewicht=Decimal(gewicht), notiz=notiz)
        session.add(neu)
        return neu

    ka1 = leistung(1, "Klassenarbeit", "1. Klassenarbeit", date(2026, 10, 1), notiz="Thema Lyrik")
    test1 = leistung(1, "Kleiner Nachweis", "Test", date(2026, 11, 1), "0.5")
    mit1 = leistung(1, "Mitarbeit", "Mitarbeit Okt", date(2026, 10, 30))
    ka2 = leistung(2, "Klassenarbeit", "2. Klassenarbeit", date(2027, 3, 1), "2")
    mit2 = leistung(2, "Mitarbeit", "Mitarbeit März", date(2027, 3, 30))

    def note(l, s, wert, status="gewertet", notiz=None):
        session.add(Note(leistung=l, schueler=s, notenwert=None if wert is None else Decimal(wert),
                         status=status, notiz=notiz))

    note(ka1, oemer, "2.3")
    note(test1, oemer, "0.7")
    note(mit1, oemer, None, "nicht_erbracht")
    note(ka2, oemer, "1.7")
    note(mit2, oemer, "5.0", "nicht_gewertet")
    note(ka1, zoe, "3.3", notiz="nachgeschrieben")
    note(test1, zoe, None, "nicht_gewertet")
    note(mit1, zoe, "1.0")
    note(ka2, zoe, "6.0")
    note(mit2, zoe, "2.0")

    # Mathe: only term 1, halves weighted 40/60, one deactivated participation.
    mathe = Kurs(klasse=hbf, fach="Mathe", gewicht_halbjahr_1=Decimal("40"),
                 gewicht_halbjahr_2=Decimal("60"))
    session.add(mathe)
    for s in (lia, tim, tim_alt):
        session.add(Kursteilnahme(kurs=mathe, schueler=s, ist_aktiv=s is not tim_alt))
    arbeit = Notengruppe(kurs=mathe, halbjahr=h1, bezeichnung="Arbeit", gewicht=Decimal("1.25"),
                         reihenfolge=0)
    a1 = Leistung(notengruppe=arbeit, bezeichnung="Arbeit 1", datum=date(2026, 9, 20),
                  gewicht=Decimal("1"))
    session.add_all([arbeit, a1])
    note(a1, lia, "4.3")
    note(a1, tim, "1.3")
    note(a1, tim_alt, None, "nicht_erbracht")
    session.commit()
    return SimpleNamespace(session=session, h1=h1, h2=h2, deutsch=deutsch, mathe=mathe,
                           oemer=oemer, zoe=zoe, lia=lia, tim=tim, kai=kai, ka1=ka1)


@pytest.fixture
def notenverwaltung(nv, db_url, tmp_path) -> Path:
    """A backup of the Notenverwaltung, as the nightly job writes it."""
    quelle = Path(db_url.replace("sqlite+pysqlite:///", ""))
    return sichere(quelle, tmp_path / "sicherungen")


def lesen(datei: Path, tmp_path: Path) -> sqlite3.Connection:
    klar = tmp_path / f"gelesen-{datei.stem}.db"
    nb.entschluesseln(datei, klar, passphrase=PASSPHRASE)
    return sqlite3.connect(klar)


def benotix_halbjahreswert(db, kurs: str, vorname: str, halbjahr: int) -> Fraction | None:
    """Benotix, single-stage (Benotix docs/notenlogik.md, section 3), from the written rows."""
    zaehler = nenner = Fraction(0)
    for status, wert, gg, lg in db.execute(
        "SELECT n.status, n.wert_hundertstel, g.gewicht_hundertstel, l.gewicht_hundertstel "
        "FROM note n JOIN leistung l ON l.id = n.leistung_id JOIN notengruppe g ON g.id = l.notengruppe_id "
        "JOIN kurs k ON k.id = g.kurs_id JOIN schueler s ON s.id = n.schueler_id "
        "WHERE k.bezeichnung = ? AND s.vorname = ? AND l.halbjahr = ? AND s.aktiv = 1",
        (kurs, vorname, halbjahr),
    ):
        if status == "NICHT_GEWERTET":
            continue
        w = Fraction(6) if status == "NICHT_ERBRACHT" else Fraction(wert, 100)
        g = Fraction(gg, 100) * Fraction(lg, 100)
        zaehler += w * g
        nenner += g
    return zaehler / nenner if nenner else None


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


# --- Photos and names ---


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


def test_namen_werden_wie_in_benotix_bereinigt():
    assert nb.bereinigt("  Anna  Maria\t") == "Anna Maria"
    assert nb.bereinigt("Lu\x07ca") == "Luca"


# --- Transfer ---


def test_uebertragung(nv, notenverwaltung, tmp_path):
    ziel = tmp_path / "ergebnis.benotix"
    b = nb.uebertragen(notenverwaltung, benotix_sicherung(tmp_path), ziel, PASSPHRASE)

    assert b.schuljahr_quelle == "2026/27" and b.schuljahr_ziel == "2026/27"
    assert b.klassen_vorhanden == ["BFS 1a"] and b.klassen_neu == ["HBF 2", "Leer 9"]
    # Ömer is already there and gets his grades; both "Tim Weg" are new pupils.
    assert b.schueler_vorhanden == 1 and b.schueler_neu == 6 and b.davon_deaktiviert == 1
    assert b.fotos_unveraendert == 1
    assert b.fotos_neu_kodiert == ["Quer, Lia (HBF 2)", "Exif, Jan (HBF 2)"]
    assert len(b.fotos_fehler) == 1 and b.fotos_fehler[0].startswith("Kaputt, Kai")
    assert b.notizen == 1
    assert b.kurse == ["Deutsch BFS 1a", "Mathe HBF 2"] and b.rundung == "KAUFMAENNISCH"
    assert b.gruppen_getrennt == ["Deutsch BFS 1a: Mitarbeit"]
    assert (b.teilnahmen, b.gruppen, b.leistungen, b.noten) == (5, 5, 6, 13)
    assert b.halbjahreswerte_geprueft == 7  # Deutsch 2 x 2, Mathe term 1 x 3
    assert b.nicht_uebernommen == {"Notizen an Klassen": 1, "Notizen an Kursen": 1,
                                   "Notizen an Leistungen": 1, "Notizen an Noten": 1}

    db = lesen(ziel, tmp_path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 7
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute(
        "SELECT bezeichnung, notensystem, rechenweise, rundung, anteil_halbjahr_1_hundertstel, "
        "anteil_halbjahr_2_hundertstel, mit_jahresnote, aktiv, nicht_erbracht FROM kurs ORDER BY id"
    ).fetchall() == [
        ("Deutsch BFS 1a", "NOTEN", "EINSTUFIG", "KAUFMAENNISCH", 5000, 5000, 1, 1, "SCHLECHTESTE"),
        ("Mathe HBF 2", "NOTEN", "EINSTUFIG", "KAUFMAENNISCH", 4000, 6000, 1, 1, "SCHLECHTESTE"),
    ]
    assert db.execute(
        "SELECT k.bezeichnung, g.bezeichnung, g.gewicht_hundertstel, g.anteil_hundertstel, g.position "
        "FROM notengruppe g JOIN kurs k ON k.id = g.kurs_id ORDER BY k.id, g.position"
    ).fetchall() == [
        ("Deutsch BFS 1a", "Klassenarbeit", 7000, 7000, 0),
        ("Deutsch BFS 1a", "Kleiner Nachweis", 3000, 3000, 1),
        ("Deutsch BFS 1a", "Mitarbeit (1. Halbjahr)", 300, 300, 2),
        ("Deutsch BFS 1a", "Mitarbeit (2. Halbjahr)", 500, 500, 3),
        ("Mathe HBF 2", "Arbeit", 125, 125, 0),
    ]
    assert db.execute(
        "SELECT g.bezeichnung, l.halbjahr, l.bezeichnung, l.datum, l.gewicht_hundertstel, l.aktiv "
        "FROM leistung l JOIN notengruppe g ON g.id = l.notengruppe_id ORDER BY l.datum"
    ).fetchall() == [
        ("Arbeit", 1, "Arbeit 1", "2026-09-20", 100, 1),
        ("Klassenarbeit", 1, "1. Klassenarbeit", "2026-10-01", 100, 1),
        ("Mitarbeit (1. Halbjahr)", 1, "Mitarbeit Okt", "2026-10-30", 100, 1),
        ("Kleiner Nachweis", 1, "Test", "2026-11-01", 50, 1),
        ("Klassenarbeit", 2, "2. Klassenarbeit", "2027-03-01", 200, 1),
        ("Mitarbeit (2. Halbjahr)", 2, "Mitarbeit März", "2027-03-30", 100, 1),
    ]
    assert sorted(db.execute(
        "SELECT s.vorname, l.bezeichnung, n.status, n.wert_hundertstel FROM note n "
        "JOIN schueler s ON s.id = n.schueler_id JOIN leistung l ON l.id = n.leistung_id"
    ).fetchall(), key=str) == sorted([
        ("Ömer", "1. Klassenarbeit", "GEWERTET", 230), ("Ömer", "Test", "GEWERTET", 70),
        ("Ömer", "Mitarbeit Okt", "NICHT_ERBRACHT", None), ("Ömer", "2. Klassenarbeit", "GEWERTET", 170),
        ("Ömer", "Mitarbeit März", "NICHT_GEWERTET", 500), ("Zoë", "1. Klassenarbeit", "GEWERTET", 330),
        ("Zoë", "Test", "NICHT_GEWERTET", None), ("Zoë", "Mitarbeit Okt", "GEWERTET", 100),
        ("Zoë", "2. Klassenarbeit", "GEWERTET", 600), ("Zoë", "Mitarbeit März", "GEWERTET", 200),
        ("Lia", "Arbeit 1", "GEWERTET", 430), ("Tim", "Arbeit 1", "GEWERTET", 130),
        ("Tim", "Arbeit 1", "NICHT_ERBRACHT", None),
    ], key=str)
    # The trigger of Benotix started the history of every grade.
    assert db.execute("SELECT count(*) FROM notenverlauf WHERE aktion = 'ANGELEGT'").fetchone()[0] == 13
    assert db.execute("SELECT min(geaendert_am) > 1_700_000_000_000 FROM note").fetchone()[0] == 1
    assert db.execute(
        "SELECT s.nachname, t.aktiv FROM kursteilnahme t JOIN schueler s ON s.id = t.schueler_id "
        "JOIN kurs k ON k.id = t.kurs_id WHERE k.bezeichnung = 'Mathe HBF 2' ORDER BY s.id"
    ).fetchall() == [("Quer", 1), ("Weg", 0), ("Weg", 1)]
    assert db.execute("SELECT s.vorname, n.text, n.kurs_id FROM notiz n JOIN schueler s ON s.id = n.schueler_id"
                      ).fetchall() == [("Zoë", "Sitzt vorne.", None)]
    # Ömer existed before: one pupil, not two.
    assert db.execute("SELECT count(*) FROM schueler WHERE vorname = 'Ömer'").fetchone()[0] == 1
    for (daten,) in db.execute("SELECT jpeg FROM schueler_foto"):
        assert nb.foto_passt(daten)
    assert db.execute("SELECT count(*) FROM klasse WHERE bezeichnung = 'Alt 1'").fetchone()[0] == 0
    assert not list(tmp_path.glob("*.teil"))


def test_halbjahreswerte_wie_in_der_notenverwaltung(nv, notenverwaltung, tmp_path):
    """The proof the transfer is about: the Notenverwaltung computes with its own
    code, Benotix's single-stage rule from the written rows; same value."""
    ziel = tmp_path / "ergebnis.benotix"
    nb.uebertragen(notenverwaltung, benotix_sicherung(tmp_path), ziel, PASSPHRASE)
    db = lesen(ziel, tmp_path)

    faelle = [(nv.deutsch, "Deutsch BFS 1a", s) for s in (nv.oemer, nv.zoe)]
    faelle += [(nv.mathe, "Mathe HBF 2", s) for s in (nv.lia, nv.tim)]
    verglichen = 0
    for kurs, name, schueler in faelle:
        for hj in (nv.h1, nv.h2):
            erwartet = halbjahresergebnis(kurs, schueler, hj)
            wert = benotix_halbjahreswert(db, name, schueler.vorname, hj.nummer)
            if erwartet is None:
                assert wert is None
                continue
            dezimal = (Decimal(wert.numerator) / Decimal(wert.denominator)).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_DOWN)
            assert dezimal == erwartet.wert, (name, schueler.vorname, hj.nummer)
            verglichen += 1
    assert verglichen == 6


def test_rundung_kommt_aus_den_einstellungen_von_benotix(notenverwaltung, tmp_path):
    sicherung = benotix_sicherung(
        tmp_path, zusatz="INSERT INTO einstellung VALUES ('kurs_rundung', 'ZUR_BESSEREN_NOTE');")
    b = nb.uebertragen(notenverwaltung, sicherung, tmp_path / "e.benotix", PASSPHRASE)
    assert b.rundung == "ZUR_BESSEREN_NOTE"
    db = lesen(tmp_path / "e.benotix", tmp_path)
    assert {r for (r,) in db.execute("SELECT rundung FROM kurs")} == {"ZUR_BESSEREN_NOTE"}


def test_selbstpruefung_merkt_einen_veraenderten_wert(notenverwaltung, tmp_path):
    # A trigger that turns every 2- into a 2 stands for any mistake in the mapping.
    sicherung = benotix_sicherung(tmp_path, zusatz="""
        CREATE TRIGGER verfaelschen AFTER INSERT ON note WHEN new.wert_hundertstel = 230
        BEGIN UPDATE note SET wert_hundertstel = 200 WHERE id = new.id; END;""")
    ziel = tmp_path / "e.benotix"
    with pytest.raises(nb.Abbruch, match="Selbstprüfung"):
        nb.uebertragen(notenverwaltung, sicherung, ziel, PASSPHRASE)
    assert not ziel.exists()


def test_zweiter_lauf_legt_keinen_kurs_doppelt_an(notenverwaltung, tmp_path):
    erstes = tmp_path / "eins.benotix"
    nb.uebertragen(notenverwaltung, benotix_sicherung(tmp_path), erstes, PASSPHRASE)
    with pytest.raises(nb.Abbruch, match="Kurs Deutsch BFS 1a: gibt es in Benotix schon"):
        nb.uebertragen(notenverwaltung, erstes, tmp_path / "zwei.benotix", PASSPHRASE)
    assert not (tmp_path / "zwei.benotix").exists()


def test_vorhandener_kurs_mit_anderer_schreibweise_bricht_ab(notenverwaltung, tmp_path):
    sicherung = benotix_sicherung(
        tmp_path, zusatz="INSERT INTO kurs(schuljahr_id, bezeichnung, notensystem, rechenweise, rundung, "
                         "mit_jahresnote) VALUES (1, 'deutsch  BFS 1a', 'NOTEN', 'ZWEISTUFIG', 'KAUFMAENNISCH', 1);")
    with pytest.raises(nb.Abbruch, match="gibt es in Benotix schon"):
        nb.uebertragen(notenverwaltung, sicherung, tmp_path / "e.benotix", PASSPHRASE)


def test_gleichnamige_schueler_mit_vorhandenem_bricht_ab(notenverwaltung, tmp_path):
    sicherung = benotix_sicherung(tmp_path, zusatz="""
        INSERT INTO klasse(schuljahr_id, bezeichnung) VALUES (1, 'HBF 2');
        INSERT INTO schueler(klasse_id, vorname, nachname) VALUES (2, 'Tim', 'Weg');""")
    with pytest.raises(nb.Abbruch, match="Weg, Tim \\(HBF 2\\): in Benotix nicht eindeutig"):
        nb.uebertragen(notenverwaltung, sicherung, tmp_path / "e.benotix", PASSPHRASE)
    assert not (tmp_path / "e.benotix").exists()


def test_festsetzungen_halten_die_uebertragung_an(nv, db_url, tmp_path):
    nv.session.add(Notenueberschreibung(schueler=nv.oemer, kurs=nv.deutsch, bezugszeitraum="halbjahr_1",
                                        notenwert=Decimal("2"), quelle="manuell"))
    nv.session.commit()
    quelle = sichere(Path(db_url.replace("sqlite+pysqlite:///", "")), tmp_path / "s")
    with pytest.raises(nb.Abbruch, match="1 festgesetzte Noten"):
        nb.uebertragen(quelle, benotix_sicherung(tmp_path), tmp_path / "e.benotix", PASSPHRASE)


def test_note_ohne_teilnahme_haelt_an(nv, db_url, tmp_path):
    nv.session.add(Note(leistung=nv.ka1, schueler=nv.kai, notenwert=Decimal("2.0"), status="gewertet"))
    nv.session.commit()
    quelle = sichere(Path(db_url.replace("sqlite+pysqlite:///", "")), tmp_path / "s")
    with pytest.raises(nb.Abbruch, match="nimmt am Kurs nicht teil"):
        nb.uebertragen(quelle, benotix_sicherung(tmp_path), tmp_path / "e.benotix", PASSPHRASE)


def test_gewicht_mit_drei_nachkommastellen_haelt_an(nv, db_url, tmp_path):
    nv.ka1.gewicht = Decimal("0.125")
    nv.session.commit()
    quelle = sichere(Path(db_url.replace("sqlite+pysqlite:///", "")), tmp_path / "s")
    with pytest.raises(nb.Abbruch, match="0.125 hat mehr als zwei Nachkommastellen"):
        nb.uebertragen(quelle, benotix_sicherung(tmp_path), tmp_path / "e.benotix", PASSPHRASE)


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

    b = nb.uebertragen(notenverwaltung, sicherung, tmp_path / "c.benotix", PASSPHRASE, "2026/2027")
    assert b.schuljahr_ziel == "2026/2027"
    # In the chosen year "BFS 1a" does not exist yet; Ömer of the other year is not matched.
    assert b.klassen_neu == ["BFS 1a", "HBF 2", "Leer 9"]
    assert b.schueler_vorhanden == 0 and b.schueler_neu == 7
