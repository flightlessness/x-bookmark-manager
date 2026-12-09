CREATE TABLE records (
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    payload TEXT NOT NULL CHECK(json_valid(payload)),
    digest TEXT NOT NULL,
    PRIMARY KEY (kind, id)
);
--> statement-breakpoint
CREATE TABLE category_edits (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT
);
--> statement-breakpoint
CREATE TABLE assignments (
    tweet_id TEXT PRIMARY KEY NOT NULL,
    category_id TEXT
);
--> statement-breakpoint
CREATE VIEW categories AS
SELECT e.id, e.name FROM category_edits e WHERE e.name IS NOT NULL
UNION ALL
SELECT r.id, json_extract(r.payload, '$.name') FROM records r
WHERE r.kind='category' AND NOT EXISTS (SELECT 1 FROM category_edits e WHERE e.id=r.id);
