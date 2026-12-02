-- Benotix schema version 7, the tables the transfer script writes and what they
-- reference, with their triggers. Copied from Benotix shared/src/commonMain/sqldelight
-- (main, 30.11.2026); SQLDelight type annotations (AS Boolean ...) removed.

-- Schuljahr.sq
CREATE TABLE schuljahr (
    id INTEGER PRIMARY KEY,
    bezeichnung TEXT NOT NULL UNIQUE CHECK (length(trim(bezeichnung)) > 0),
    aktuelles_halbjahr INTEGER NOT NULL DEFAULT 1 CHECK (aktuelles_halbjahr IN (1, 2))
);

-- Schuljahr.sq
CREATE TABLE klasse (
    id INTEGER PRIMARY KEY,
    schuljahr_id INTEGER NOT NULL REFERENCES schuljahr(id),
    bezeichnung TEXT NOT NULL CHECK (length(trim(bezeichnung)) > 0),
    UNIQUE (schuljahr_id, bezeichnung)
);

-- Schuljahr.sq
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

-- Schuljahr.sq
CREATE TABLE schueler_foto (
    schueler_id INTEGER PRIMARY KEY REFERENCES schueler(id) ON DELETE CASCADE,
    jpeg BLOB NOT NULL
);

-- Notiz.sq
CREATE TABLE notiz (
    id INTEGER PRIMARY KEY,
    schueler_id INTEGER NOT NULL REFERENCES schueler(id),
    kurs_id INTEGER REFERENCES kurs(id),
    datum TEXT NOT NULL CHECK (datum GLOB '[0-9][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]'),
    text TEXT NOT NULL CHECK (length(trim(text)) > 0),
    zeitpunkt INTEGER NOT NULL
);

-- Notiz.sq
CREATE TRIGGER notiz_papierkorb_anlegen
BEFORE INSERT ON notiz
WHEN (SELECT papierkorb_seit IS NOT NULL FROM schueler WHERE id = new.schueler_id) OR coalesce((SELECT papierkorb_seit IS NOT NULL FROM kurs WHERE id = new.kurs_id), 0)
BEGIN
    SELECT RAISE(ABORT, 'im Papierkorb');
END;

-- Notiz.sq
CREATE TRIGGER notiz_papierkorb_aendern
BEFORE UPDATE ON notiz
WHEN (SELECT papierkorb_seit IS NOT NULL FROM schueler WHERE id = new.schueler_id) OR coalesce((SELECT papierkorb_seit IS NOT NULL FROM kurs WHERE id = new.kurs_id), 0)
BEGIN
    SELECT RAISE(ABORT, 'im Papierkorb');
END;

-- Kurs.sq
CREATE TABLE kurs (
    id INTEGER PRIMARY KEY,
    schuljahr_id INTEGER NOT NULL REFERENCES schuljahr(id),
    bezeichnung TEXT NOT NULL CHECK (length(trim(bezeichnung)) > 0),
    notensystem TEXT NOT NULL CHECK (notensystem IN ('NOTEN', 'PUNKTE')),
    rechenweise TEXT NOT NULL CHECK (rechenweise IN ('EINSTUFIG', 'ZWEISTUFIG')),
    rundung TEXT NOT NULL CHECK (rundung IN ('KAUFMAENNISCH', 'ZUR_BESSEREN_NOTE')),
    anteil_halbjahr_1_hundertstel INTEGER NOT NULL DEFAULT 5000 CHECK (anteil_halbjahr_1_hundertstel >= 0),
    anteil_halbjahr_2_hundertstel INTEGER NOT NULL DEFAULT 5000 CHECK (anteil_halbjahr_2_hundertstel >= 0),
    mit_jahresnote INTEGER NOT NULL CHECK (mit_jahresnote IN (0, 1)),
    aktiv INTEGER NOT NULL DEFAULT 1 CHECK (aktiv IN (0, 1)),
    nicht_erbracht TEXT NOT NULL DEFAULT 'SCHLECHTESTE',
    papierkorb_seit INTEGER,
    CHECK (anteil_halbjahr_1_hundertstel + anteil_halbjahr_2_hundertstel > 0)
);

-- Kurs.sq
CREATE TRIGGER kurs_nicht_erbracht_anlegen
BEFORE INSERT ON kurs
WHEN new.nicht_erbracht NOT IN ('SCHLECHTESTE', 'ZAEHLT_NICHT')
BEGIN
    SELECT RAISE(ABORT, 'nicht_erbracht ist SCHLECHTESTE oder ZAEHLT_NICHT');
END;

-- Kurs.sq
CREATE TRIGGER kurs_nicht_erbracht_aendern
BEFORE UPDATE OF nicht_erbracht ON kurs
WHEN new.nicht_erbracht NOT IN ('SCHLECHTESTE', 'ZAEHLT_NICHT')
BEGIN
    SELECT RAISE(ABORT, 'nicht_erbracht ist SCHLECHTESTE oder ZAEHLT_NICHT');
END;

-- Kurs.sq
CREATE TABLE kursteilnahme (
    kurs_id INTEGER NOT NULL REFERENCES kurs(id),
    schueler_id INTEGER NOT NULL REFERENCES schueler(id),
    aktiv INTEGER NOT NULL DEFAULT 1 CHECK (aktiv IN (0, 1)),
    PRIMARY KEY (kurs_id, schueler_id)
);

-- Kurs.sq
CREATE TRIGGER kursteilnahme_im_schuljahr_anlegen
BEFORE INSERT ON kursteilnahme
WHEN (SELECT schuljahr_id FROM kurs WHERE id = new.kurs_id) IS NOT
     (SELECT k.schuljahr_id FROM schueler s JOIN klasse k ON k.id = s.klasse_id WHERE s.id = new.schueler_id)
BEGIN
    SELECT RAISE(ABORT, 'Kursteilnahme aus einem anderen Schuljahr');
END;

-- Kurs.sq
CREATE TRIGGER kursteilnahme_im_schuljahr_aendern
BEFORE UPDATE OF kurs_id, schueler_id ON kursteilnahme
WHEN (SELECT schuljahr_id FROM kurs WHERE id = new.kurs_id) IS NOT
     (SELECT k.schuljahr_id FROM schueler s JOIN klasse k ON k.id = s.klasse_id WHERE s.id = new.schueler_id)
BEGIN
    SELECT RAISE(ABORT, 'Kursteilnahme aus einem anderen Schuljahr');
END;

-- Kurs.sq
CREATE TABLE notengruppe (
    id INTEGER PRIMARY KEY,
    kurs_id INTEGER NOT NULL REFERENCES kurs(id),
    bezeichnung TEXT NOT NULL CHECK (length(trim(bezeichnung)) > 0),
    gewicht_hundertstel INTEGER NOT NULL CHECK (gewicht_hundertstel >= 0),
    anteil_hundertstel INTEGER NOT NULL CHECK (anteil_hundertstel >= 0),
    position INTEGER NOT NULL,
    UNIQUE (kurs_id, bezeichnung)
);

-- Kurs.sq
CREATE TRIGGER kurs_notensystem_fest
BEFORE UPDATE OF notensystem ON kurs
WHEN old.notensystem <> new.notensystem AND EXISTS (
    SELECT 1 FROM note n
    JOIN leistung l ON l.id = n.leistung_id
    JOIN notengruppe g ON g.id = l.notengruppe_id
    WHERE g.kurs_id = old.id
)
BEGIN
    SELECT RAISE(ABORT, 'Notensystem eines Kurses mit Noten');
END;

-- Notenschluessel.sq
CREATE TABLE notenschluessel (
    id INTEGER PRIMARY KEY,
    bezeichnung TEXT NOT NULL UNIQUE CHECK (length(trim(bezeichnung)) > 0),
    notensystem TEXT NOT NULL CHECK (notensystem IN ('NOTEN', 'PUNKTE'))
);

-- Notenschluessel.sq
CREATE TABLE notenschluessel_stufe (
    notenschluessel_id INTEGER NOT NULL REFERENCES notenschluessel(id) ON DELETE CASCADE,
    min_prozent_hundertstel INTEGER NOT NULL CHECK (min_prozent_hundertstel BETWEEN 0 AND 10000),
    wert_hundertstel INTEGER NOT NULL CHECK (wert_hundertstel BETWEEN 0 AND 1500),
    PRIMARY KEY (notenschluessel_id, min_prozent_hundertstel)
);

-- Leistung.sq
CREATE TABLE leistung (
    id INTEGER PRIMARY KEY,
    notengruppe_id INTEGER NOT NULL REFERENCES notengruppe(id),
    halbjahr INTEGER NOT NULL CHECK (halbjahr IN (1, 2)),
    bezeichnung TEXT NOT NULL CHECK (length(trim(bezeichnung)) > 0),
    datum TEXT NOT NULL CHECK (datum GLOB '[0-9][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]'),
    gewicht_hundertstel INTEGER NOT NULL DEFAULT 100 CHECK (gewicht_hundertstel >= 0),
    hoechstpunkte_hundertstel INTEGER CHECK (hoechstpunkte_hundertstel > 0),
    schluessel_bezeichnung TEXT CHECK (length(trim(schluessel_bezeichnung)) > 0),
    schluessel_system TEXT CHECK (schluessel_system IN ('NOTEN', 'PUNKTE')),
    schluessel_mitgeliefert TEXT,
    notenschluessel_id INTEGER REFERENCES notenschluessel(id) ON DELETE SET NULL,
    schluessel_angepasst INTEGER NOT NULL DEFAULT 0 CHECK (schluessel_angepasst IN (0, 1)),
    aktiv INTEGER NOT NULL DEFAULT 1,
    gesperrt INTEGER NOT NULL DEFAULT 0,
    papierkorb_seit INTEGER,
    CHECK ((hoechstpunkte_hundertstel IS NULL) = (schluessel_bezeichnung IS NULL)),
    CHECK ((hoechstpunkte_hundertstel IS NULL) = (schluessel_system IS NULL)),
    CHECK (hoechstpunkte_hundertstel IS NOT NULL OR
        (schluessel_mitgeliefert IS NULL AND notenschluessel_id IS NULL AND schluessel_angepasst = 0)),
    CHECK (schluessel_mitgeliefert IS NULL OR notenschluessel_id IS NULL)
);

-- Leistung.sq
CREATE TABLE leistung_stufe (
    leistung_id INTEGER NOT NULL REFERENCES leistung(id) ON DELETE CASCADE,
    min_prozent_hundertstel INTEGER NOT NULL CHECK (min_prozent_hundertstel BETWEEN 0 AND 10000),
    wert_hundertstel INTEGER NOT NULL CHECK (wert_hundertstel BETWEEN 0 AND 1500),
    PRIMARY KEY (leistung_id, min_prozent_hundertstel)
);

-- Leistung.sq
CREATE TRIGGER leistung_eingabeart_fest
BEFORE UPDATE OF hoechstpunkte_hundertstel ON leistung
WHEN (old.hoechstpunkte_hundertstel IS NULL) <> (new.hoechstpunkte_hundertstel IS NULL)
    AND EXISTS (SELECT 1 FROM note WHERE leistung_id = old.id)
BEGIN
    SELECT RAISE(ABORT, 'Eingabeart einer Leistung mit Noten');
END;

-- Leistung.sq
CREATE TRIGGER leistung_aktiv_anlegen
BEFORE INSERT ON leistung
WHEN new.aktiv NOT IN (0, 1)
BEGIN
    SELECT RAISE(ABORT, 'aktiv ist 0 oder 1');
END;

-- Leistung.sq
CREATE TRIGGER leistung_aktiv_aendern
BEFORE UPDATE OF aktiv ON leistung
WHEN new.aktiv NOT IN (0, 1)
BEGIN
    SELECT RAISE(ABORT, 'aktiv ist 0 oder 1');
END;

-- Leistung.sq
CREATE TRIGGER leistung_gesperrt_anlegen
BEFORE INSERT ON leistung
WHEN new.gesperrt NOT IN (0, 1)
BEGIN
    SELECT RAISE(ABORT, 'gesperrt ist 0 oder 1');
END;

-- Leistung.sq
CREATE TRIGGER leistung_gesperrt_aendern
BEFORE UPDATE OF gesperrt ON leistung
WHEN new.gesperrt NOT IN (0, 1)
BEGIN
    SELECT RAISE(ABORT, 'gesperrt ist 0 oder 1');
END;

-- Leistung.sq
CREATE TRIGGER leistung_im_kurs
BEFORE UPDATE OF notengruppe_id ON leistung
WHEN (SELECT kurs_id FROM notengruppe WHERE id = old.notengruppe_id) IS NOT
     (SELECT kurs_id FROM notengruppe WHERE id = new.notengruppe_id)
BEGIN
    SELECT RAISE(ABORT, 'Leistung in einen anderen Kurs');
END;

-- Note.sq
CREATE TABLE note (
    id INTEGER PRIMARY KEY,
    leistung_id INTEGER NOT NULL REFERENCES leistung(id),
    schueler_id INTEGER NOT NULL REFERENCES schueler(id),
    status TEXT NOT NULL CHECK (status IN ('GEWERTET', 'NICHT_GEWERTET', 'NICHT_ERBRACHT')),
    wert_hundertstel INTEGER CHECK (wert_hundertstel BETWEEN 0 AND 1500),
    punkte_hundertstel INTEGER CHECK (punkte_hundertstel >= 0),
    grund TEXT NOT NULL CHECK (grund IN ('EINGABE', 'NEUBERECHNUNG')),
    geaendert_am INTEGER NOT NULL,
    UNIQUE (leistung_id, schueler_id),
    CHECK (status <> 'GEWERTET' OR wert_hundertstel IS NOT NULL),
    CHECK (status <> 'NICHT_ERBRACHT' OR (wert_hundertstel IS NULL AND punkte_hundertstel IS NULL)),
    CHECK (punkte_hundertstel IS NULL OR wert_hundertstel IS NOT NULL)
);

-- Note.sq
CREATE TABLE notenverlauf (
    id INTEGER PRIMARY KEY,
    note_id INTEGER NOT NULL,
    leistung_id INTEGER NOT NULL REFERENCES leistung(id),
    schueler_id INTEGER NOT NULL REFERENCES schueler(id),
    aktion TEXT NOT NULL CHECK (aktion IN ('ANGELEGT', 'GEAENDERT', 'ENTFERNT')),
    grund TEXT NOT NULL CHECK (grund IN ('EINGABE', 'NEUBERECHNUNG')),
    status_alt TEXT,
    wert_alt_hundertstel INTEGER,
    punkte_alt_hundertstel INTEGER,
    status_neu TEXT,
    wert_neu_hundertstel INTEGER,
    punkte_neu_hundertstel INTEGER,
    zeitpunkt INTEGER NOT NULL
);

-- Note.sq
CREATE TRIGGER note_pruefen_anlegen
BEFORE INSERT ON note
BEGIN
    SELECT RAISE(ABORT, 'Note außerhalb des Kurses') WHERE NOT EXISTS (
        SELECT 1 FROM leistung l
        JOIN notengruppe g ON g.id = l.notengruppe_id
        JOIN kursteilnahme t ON t.kurs_id = g.kurs_id
        WHERE l.id = new.leistung_id AND t.schueler_id = new.schueler_id
    );
    SELECT RAISE(ABORT, 'Wert passt nicht zum Notensystem') WHERE new.wert_hundertstel IS NOT NULL AND
        CASE (SELECT k.notensystem FROM kurs k
              JOIN notengruppe g ON g.kurs_id = k.id
              JOIN leistung l ON l.notengruppe_id = g.id
              WHERE l.id = new.leistung_id)
            WHEN 'NOTEN' THEN new.wert_hundertstel NOT IN
                (70, 100, 130, 170, 200, 230, 270, 300, 330, 370, 400, 430, 470, 500, 530, 600)
            ELSE new.wert_hundertstel % 100 <> 0
        END;
    SELECT RAISE(ABORT, 'Punkte passen nicht zur Leistung') FROM leistung l WHERE l.id = new.leistung_id AND (
        (l.hoechstpunkte_hundertstel IS NULL AND new.punkte_hundertstel IS NOT NULL) OR
        (l.hoechstpunkte_hundertstel IS NOT NULL AND new.wert_hundertstel IS NOT NULL AND new.punkte_hundertstel IS NULL) OR
        new.punkte_hundertstel > l.hoechstpunkte_hundertstel
    );
END;

-- Note.sq
CREATE TRIGGER note_pruefen_aendern
BEFORE UPDATE ON note
BEGIN
    SELECT RAISE(ABORT, 'Note außerhalb des Kurses') WHERE NOT EXISTS (
        SELECT 1 FROM leistung l
        JOIN notengruppe g ON g.id = l.notengruppe_id
        JOIN kursteilnahme t ON t.kurs_id = g.kurs_id
        WHERE l.id = new.leistung_id AND t.schueler_id = new.schueler_id
    );
    SELECT RAISE(ABORT, 'Wert passt nicht zum Notensystem') WHERE new.wert_hundertstel IS NOT NULL AND
        CASE (SELECT k.notensystem FROM kurs k
              JOIN notengruppe g ON g.kurs_id = k.id
              JOIN leistung l ON l.notengruppe_id = g.id
              WHERE l.id = new.leistung_id)
            WHEN 'NOTEN' THEN new.wert_hundertstel NOT IN
                (70, 100, 130, 170, 200, 230, 270, 300, 330, 370, 400, 430, 470, 500, 530, 600)
            ELSE new.wert_hundertstel % 100 <> 0
        END;
    SELECT RAISE(ABORT, 'Punkte passen nicht zur Leistung') FROM leistung l WHERE l.id = new.leistung_id AND (
        (l.hoechstpunkte_hundertstel IS NULL AND new.punkte_hundertstel IS NOT NULL) OR
        (l.hoechstpunkte_hundertstel IS NOT NULL AND new.wert_hundertstel IS NOT NULL AND new.punkte_hundertstel IS NULL) OR
        new.punkte_hundertstel > l.hoechstpunkte_hundertstel
    );
END;

-- Note.sq
CREATE TRIGGER note_bleibt_bei_leistung_und_schueler
BEFORE UPDATE OF leistung_id, schueler_id ON note
WHEN old.leistung_id IS NOT new.leistung_id OR old.schueler_id IS NOT new.schueler_id
BEGIN
    SELECT RAISE(ABORT, 'Note gehört zu Leistung und Schüler');
END;

-- Note.sq
CREATE TRIGGER note_verlauf_anlegen
AFTER INSERT ON note
BEGIN
    INSERT INTO notenverlauf(note_id, leistung_id, schueler_id, aktion, grund,
        status_neu, wert_neu_hundertstel, punkte_neu_hundertstel, zeitpunkt)
    VALUES (new.id, new.leistung_id, new.schueler_id, 'ANGELEGT', new.grund,
        new.status, new.wert_hundertstel, new.punkte_hundertstel, new.geaendert_am);
END;

-- Note.sq
CREATE TRIGGER note_verlauf_aendern
AFTER UPDATE ON note
WHEN old.status IS NOT new.status OR old.wert_hundertstel IS NOT new.wert_hundertstel
    OR old.punkte_hundertstel IS NOT new.punkte_hundertstel
BEGIN
    INSERT INTO notenverlauf(note_id, leistung_id, schueler_id, aktion, grund,
        status_alt, wert_alt_hundertstel, punkte_alt_hundertstel,
        status_neu, wert_neu_hundertstel, punkte_neu_hundertstel, zeitpunkt)
    VALUES (new.id, new.leistung_id, new.schueler_id, 'GEAENDERT', new.grund,
        old.status, old.wert_hundertstel, old.punkte_hundertstel,
        new.status, new.wert_hundertstel, new.punkte_hundertstel, new.geaendert_am);
END;

-- Note.sq
CREATE TRIGGER note_verlauf_entfernen
AFTER DELETE ON note
BEGIN
    INSERT INTO notenverlauf(note_id, leistung_id, schueler_id, aktion, grund,
        status_alt, wert_alt_hundertstel, punkte_alt_hundertstel, zeitpunkt)
    VALUES (old.id, old.leistung_id, old.schueler_id, 'ENTFERNT', 'EINGABE',
        old.status, old.wert_hundertstel, old.punkte_hundertstel,
        CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER));
END;

-- Note.sq
CREATE TRIGGER notenverlauf_nur_anhaengen
BEFORE UPDATE ON notenverlauf
BEGIN
    SELECT RAISE(ABORT, 'Der Verlauf wird nur angehängt');
END;

-- Note.sq
CREATE TRIGGER note_papierkorb_anlegen
BEFORE INSERT ON note
WHEN (SELECT l.papierkorb_seit IS NOT NULL OR k.papierkorb_seit IS NOT NULL
        FROM leistung l JOIN notengruppe g ON g.id = l.notengruppe_id JOIN kurs k ON k.id = g.kurs_id WHERE l.id = new.leistung_id)
    OR (SELECT papierkorb_seit IS NOT NULL FROM schueler WHERE id = new.schueler_id)
BEGIN
    SELECT RAISE(ABORT, 'im Papierkorb');
END;

-- Note.sq
CREATE TRIGGER note_papierkorb_aendern
BEFORE UPDATE ON note
WHEN (SELECT l.papierkorb_seit IS NOT NULL OR k.papierkorb_seit IS NOT NULL
        FROM leistung l JOIN notengruppe g ON g.id = l.notengruppe_id JOIN kurs k ON k.id = g.kurs_id WHERE l.id = new.leistung_id)
    OR (SELECT papierkorb_seit IS NOT NULL FROM schueler WHERE id = new.schueler_id)
BEGIN
    SELECT RAISE(ABORT, 'im Papierkorb');
END;

-- Einstellung.sq
CREATE TABLE einstellung (
    schluessel TEXT PRIMARY KEY,
    wert TEXT NOT NULL
);
