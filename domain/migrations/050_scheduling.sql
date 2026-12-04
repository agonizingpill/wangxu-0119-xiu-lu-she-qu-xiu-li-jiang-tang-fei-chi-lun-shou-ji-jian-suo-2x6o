CREATE TABLE lesson_advice (
    id INTEGER PRIMARY KEY,
    slot TEXT NOT NULL,
    instructor TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('open','adopted')),
    edition TEXT NOT NULL REFERENCES editions(code),
    generation INTEGER NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE advice_requests (
    advice INTEGER NOT NULL REFERENCES lesson_advice(id),
    lesson TEXT NOT NULL,
    query TEXT,
    search INTEGER REFERENCES searches(id),
    mode TEXT NOT NULL CHECK(mode IN ('view','touch')),
    minutes INTEGER NOT NULL CHECK(minutes>0),
    themes TEXT NOT NULL,
    score REAL,
    blocked_because TEXT,
    PRIMARY KEY(advice,lesson)
);
CREATE TABLE advice_assignments (
    advice INTEGER NOT NULL REFERENCES lesson_advice(id),
    lesson TEXT NOT NULL,
    entry INTEGER NOT NULL REFERENCES notebook_entries(id),
    serial TEXT NOT NULL REFERENCES specimens(serial),
    specimen_revision INTEGER NOT NULL,
    theme TEXT NOT NULL,
    relevance REAL NOT NULL,
    PRIMARY KEY(advice,entry),
    UNIQUE(advice,serial),
    FOREIGN KEY(advice,lesson) REFERENCES advice_requests(advice,lesson)
);
CREATE TABLE lesson_plans (
    code TEXT PRIMARY KEY,
    advice INTEGER NOT NULL REFERENCES lesson_advice(id),
    slot TEXT NOT NULL,
    instructor TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('booked','cancelled')),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE lesson_loans (
    plan TEXT NOT NULL REFERENCES lesson_plans(code),
    slot TEXT NOT NULL,
    lesson TEXT NOT NULL,
    serial TEXT NOT NULL REFERENCES specimens(serial),
    entry INTEGER NOT NULL REFERENCES notebook_entries(id),
    state TEXT NOT NULL CHECK(state IN ('pending','received','released')),
    receipt TEXT,
    PRIMARY KEY(plan,serial)
);
CREATE UNIQUE INDEX active_slot_loan ON lesson_loans(slot,serial) WHERE state IN ('pending','received');
