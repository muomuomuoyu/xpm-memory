"""Rebuildable Markdown search index."""
from collections import Counter
import json
from pathlib import Path
import re
import sqlite3

from .storage import (Error, KINDS, database, deserialize, fold_accents, json_text, norm,
                      transaction, validate_record)

TERMS = re.compile(r"[\u3400-\u9fff]+|[a-z0-9_]+", re.I)
ALIASES = (
    ("architecture", "架构", "arch", "system design"),
    ("testing", "测试", "test", "tests", "qa"),
    ("performance", "性能", "optimization", "优化"),
    ("security", "安全", "auth", "authentication"),
    ("database", "数据库", "sql", "sqlite"),
)
ARCHIVED = {"superseded", "deprecated", "conflicted"}
STALE_VALIDITIES = ("superseded", "deprecated", "conflicted", "source_changed", "source_missing", "review_required", "historical")
KNOWLEDGE = ("chapter", "decision", "failure")
INDEX_VERSION = 4


def terms(text):
    words = []
    for value in TERMS.findall(fold_accents(text)):
        if len(value) > 1 and "\u3400" <= value[0] <= "\u9fff":
            words.extend(value[i:i + 2] for i in range(len(value) - 1))
        else:
            words.append(value)
    return words


def query_terms(query, aliases):
    text = fold_accents(query)
    raw_tokens = set(TERMS.findall(text))
    expanded = [text]
    for group in aliases:
        matched = False
        for word in group:
            w = fold_accents(word)
            if not w:
                continue
            if w.isascii() and len(w) <= 3:
                if w in raw_tokens:
                    matched = True
                    break
            elif w in text:
                matched = True
                break
        if matched:
            expanded.extend(group)
    return list(dict.fromkeys(terms(" ".join(expanded))))[:70]


def _has_signal(text, raw_tokens, signals):
    for sig in signals:
        s = fold_accents(sig)
        if s.isascii() and len(s) <= 4:
            if s in raw_tokens:
                return True
        elif s in text:
            return True
    return False


def infer_domain_policy(query, profiles=None):
    text = fold_accents(query or "")
    raw_tokens = set(TERMS.findall(text))
    if not profiles:
        return None, {}, set(), raw_tokens, []
    matched = []
    for name, cfg in profiles.items():
        if _has_signal(text, raw_tokens, cfg.get("signals", ())):
            matched.append((name, cfg))
    if len(matched) != 1:
        return None, {}, set(), raw_tokens, []
    name, cfg = matched[0]
    preferred = dict(cfg.get("preferred", {}))
    excluded = set(cfg.get("excluded", ()))
    for opt_cat, allow_tokens in cfg.get("exclude_unless_tokens", {}).items():
        if not any(fold_accents(tok) in raw_tokens for tok in allow_tokens):
            excluded.add(opt_cat)
    conditional = cfg.get("conditional_markers", [])
    return name, preferred, excluded, raw_tokens, conditional


def weight(text):
    return sum(2 if ord(char) > 127 else .3 for char in text).__ceil__()


def clip(text, budget):
    if weight(text) <= budget:
        return text
    low, high = 0, len(text)
    while low < high:
        center = (low + high + 1) // 2
        if weight(text[:center] + "…") <= budget:
            low = center
        else:
            high = center - 1
    return text[:low] + ("…" if budget >= 2 else "")


def similarity(a, b):
    left, right = set(terms(a)), set(terms(b))
    return len(left & right) / max(1, len(left | right))


class Index:
    def __init__(self, root, file, categories, fallback=False):
        self.root = root
        self.db = database(file)
        self.categories = categories
        self.aliases = ALIASES
        glossary = self.root / ".memory" / "ALIASES.json"
        if glossary.is_file():
            self.aliases = (*ALIASES, *json.loads(glossary.read_text(encoding="utf-8")))
        profiles_file = self.root / ".memory" / "PROFILES.json"
        self.profiles = json.loads(profiles_file.read_text(encoding="utf-8")) if profiles_file.is_file() else {}
        # IF NOT EXISTS checks the catalog, not the module on this connection.
        # An unknown PRAGMA normally returns no rows; restricted builds can reject it.
        try:
            has_fts5 = any(row[0] == "fts5" for row in self.db.execute("PRAGMA module_list"))
        except (sqlite3.OperationalError, sqlite3.NotSupportedError):
            has_fts5 = False
        previous = self.db.execute("PRAGMA user_version").fetchone()[0]
        if previous not in (0, 1, 2, 3, INDEX_VERSION):
            raise Error("索引版本需要升级，请重建")
        if previous != INDEX_VERSION:
            with transaction(self.db):
                self.db.execute("DROP TABLE IF EXISTS docs")
                if has_fts5:
                    self.db.execute("DROP TABLE IF EXISTS fts")
                self.db.execute("DROP TABLE IF EXISTS info")
                self.db.execute(f"PRAGMA user_version = {INDEX_VERSION}")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS docs (
                id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, data TEXT NOT NULL,
                title TEXT NOT NULL, category TEXT NOT NULL, type TEXT NOT NULL,
                status TEXT NOT NULL, scope TEXT NOT NULL, hash TEXT NOT NULL, tokens TEXT NOT NULL,
                knowledge_key TEXT NOT NULL DEFAULT '', validity TEXT NOT NULL DEFAULT 'unverified'
            );
            CREATE INDEX IF NOT EXISTS docs_subject ON docs(category, type, scope, hash);
            CREATE INDEX IF NOT EXISTS docs_hash ON docs(hash);
            CREATE INDEX IF NOT EXISTS docs_key ON docs(knowledge_key, scope, status);
            CREATE TABLE IF NOT EXISTS info (key TEXT PRIMARY KEY, value TEXT);
        """)
        self.fts = has_fts5 and not fallback
        if self.fts:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(id UNINDEXED, title, labels, body)")

        # Forced fallback changes the query algorithm; a writable FTS5 table
        # can still be kept current for other processes using the same index.
        self.maintain_fts = self.fts or (has_fts5 and bool(self.db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='fts'").fetchone()))

    def paths(self):
        for folder in {*KINDS.values(), "archive"}:
            yield from (self.root / ".memory" / folder).rglob("*.md")

    def load_path(self, path, *, checked_parent=False):
        path = self.root / path
        if path.is_symlink() or (not checked_parent and not path.resolve().is_relative_to(self.root)):
            raise Error("记忆文件不存在或不在工作区内")
        record = deserialize(path.read_text(encoding="utf-8"))
        validate_record(record, self.categories, allow_v1_provenance=True)
        if path.stem != record["id"]:
            raise Error(f"文件名与记忆 ID 不符 {path.name}")
        return record

    def upsert(self, path, record):
        relative = Path(path).as_posix()
        knowledge_key = record.get("knowledge_key", "")
        validity = record.get("validity") or (
            "superseded" if record["status"] == "superseded" else
            "deprecated" if record["status"] == "deprecated" else
            "conflicted" if record["status"] == "conflicted" else
            "review_required" if record["status"] == "review_required" else
            "valid" if record["status"] in {"verified", "user_approved"} else
            "unverified"
        )
        title = " ".join(terms(record["title"] + " " + " ".join(record["aliases"])))
        labels = " ".join(terms(" ".join([
            record["category"], record["scope"], record.get("provenance", ""), knowledge_key,
            *record["tags"], *record["keywords"], *record["entities"],
            *record["affected_assets"], *record["affected_files"], *record.get("applicable_to", []),
        ])))
        body = " ".join(terms(record["summary"] + " " + record["body"]))
        data = {key: val for key, val in record.items() if key != "body"}
        existing = self.db.execute("SELECT rowid FROM docs WHERE id=?", (record["id"],)).fetchone()
        rowid = self.db.execute("""INSERT INTO docs VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            path=excluded.path,data=excluded.data,title=excluded.title,category=excluded.category,type=excluded.type,
            status=excluded.status,scope=excluded.scope,hash=excluded.hash,tokens=excluded.tokens,
            knowledge_key=excluded.knowledge_key,validity=excluded.validity RETURNING rowid""",
            (record["id"], relative, json_text(data), fold_accents(record["title"]), record["category"], record["type"],
             record["status"], record["scope"], record["content_hash"], " " + " ".join([title, labels, body]) + " ",
             knowledge_key, validity)).fetchone()[0]
        if self.maintain_fts:
            if existing:
                self.db.execute("DELETE FROM fts WHERE rowid=?", (rowid,))
            self.db.execute("INSERT INTO fts(rowid,id,title,labels,body) VALUES(?,?,?,?,?)", (rowid, record["id"], title, labels, body))
        else:
            self.db.execute("DELETE FROM info WHERE key='fts_ready'")

    def rebuild(self):
        with transaction(self.db):
            self.db.execute("DELETE FROM docs")
            if self.maintain_fts:
                self.db.execute("DELETE FROM fts")
            seen = set()
            parents = set()
            for path in self.paths():
                relative = path.relative_to(self.root).as_posix()
                parent = path.parent
                if parent not in parents:
                    if not parent.resolve().is_relative_to(self.root):
                        raise Error("记忆目录路径越界")
                    parents.add(parent)
                record = self.load_path(relative, checked_parent=True)
                if record["id"] in seen:
                    raise Error(f"记忆文件存在重复 ID {record['id']}")
                seen.add(record["id"])
                self.upsert(relative, record)
            self.db.execute("INSERT OR REPLACE INTO info VALUES('ready', '1')")
            if self.maintain_fts:
                self.db.execute("INSERT OR REPLACE INTO info VALUES('fts_ready', '2')")
            else:
                self.db.execute("DELETE FROM info WHERE key='fts_ready'")
        return len(seen)

    def ready(self):
        key, version = ("fts_ready", "2") if self.fts else ("ready", "1")
        return self.db.execute("SELECT 1 FROM info WHERE key=? AND value=?", (key, version)).fetchone() is not None

    def get(self, memory_id):
        row = self.db.execute("SELECT path FROM docs WHERE id=?", (memory_id,)).fetchone()
        if row is None and isinstance(memory_id, str) and len(memory_id) >= 6:
            matches = self.db.execute("SELECT id, path FROM docs WHERE id LIKE ? LIMIT 3", (memory_id + "%",)).fetchall()
            if len(matches) == 1:
                row = matches[0]
            elif len(matches) > 1:
                raise Error(f"记忆 ID 前缀不唯一 {memory_id}，请提供更长前缀")
        if row is None:
            raise Error(f"找不到记忆 {memory_id}（请用 search / failures 核对 ID，或使用 8 位前缀；记忆库在独立位置，勿查找项目本地 .memory）")
        return row["path"], self.load_path(row["path"])

    def list(self, kind=None):
        rows = self.db.execute("SELECT data,path FROM docs WHERE type=? ORDER BY path", (kind,)) if kind else self.db.execute(
            "SELECT data,path FROM docs ORDER BY path")
        return [{**json.loads(row["data"]), "path": row["path"]} for row in rows]

    def search(self, query, *, limit=8, category=None, scope=None, history=False,
               failures=False, skip=None, branch="", base="", candidates=20, strict=False,
               provenance=None, include_unverified=True):
        tokens = query_terms(query or "", self.aliases)
        has_filter = bool((scope and scope not in {"all", "project"}) or category or provenance)
        if not tokens and not has_filter:
            return []
        limit = max(1, min(int(limit), 200))
        candidates = max(limit, min(int(candidates), 500))
        types = ("failure",) if failures else None if history else KNOWLEDGE
        filters = []
        params = []
        if scope and scope != "all":
            filters.append("d.scope IN (?, 'project')")
            params.append(scope)
        elif scope is None:
            filters.append("d.scope='project'")
        if category:
            filters.append("d.category=?")
            params.append(category)
        if provenance:
            filters.append("COALESCE(json_extract(d.data,'$.provenance'),'')=?")
            params.append(provenance)
        if types:
            filters.append("d.type IN (" + ",".join("?" for _ in types) + ")")
            params.extend(types)
        if not history:
            filters.append("d.status NOT IN ('superseded','deprecated','conflicted','review_required')")
            filters.append("d.validity NOT IN ('superseded','deprecated','conflicted','source_changed','source_missing','review_required','historical')")
            if not include_unverified:
                filters.append("d.status IN ('verified','user_approved') AND d.validity='valid'")
        if strict:
            filters.append("COALESCE(json_extract(d.data,'$.git_branch'),'') IN ('',?)")
            filters.append("COALESCE(json_extract(d.data,'$.git_base_commit'),'') IN ('',?)")
            params.extend([branch, base])
        where = " AND ".join(filters) or "1=1"
        query_norm = fold_accents(query or "")
        domain, preferred_cats, excluded_cats, raw_tokens, conditional_rules = infer_domain_policy(
            query or "", getattr(self, "profiles", None)
        )
        if category:
            excluded_cats = set()
        if not tokens:
            rows = self.db.execute(f"SELECT d.*, 0 AS rank FROM docs d WHERE {where} LIMIT ?", (*params, candidates)).fetchall()
            exact = []
        else:
            exact = self.db.execute(
                f"SELECT d.*, 0 AS rank FROM docs d WHERE {where} AND instr(d.title,?) > 0 LIMIT ?",
                (*params, query_norm, candidates)).fetchall()
            if self.fts:
                rows = self.db.execute(
                    f"""SELECT d.*, bm25(fts,0,8,5,1) AS rank FROM fts JOIN docs d ON d.rowid=fts.rowid
                    WHERE {where} AND fts MATCH ? ORDER BY rank LIMIT ?""",
                    (*params, " OR ".join(f'"{token}"' for token in tokens), candidates)).fetchall()
            else:
                rows = []
                for row in self.db.execute(f"SELECT d.*,0 AS rank FROM docs d WHERE {where}", params):
                    matches = sum(f" {token} " in row["tokens"] for token in tokens)
                    if matches:
                        rows.append((matches, row))
                rows = [row for _, row in sorted(rows, key=lambda item: -item[0])[:candidates]]
        results = []
        unique = {}
        for row in [*rows, *exact]:
            if row["id"] not in unique:
                unique[row["id"]] = row
        for row in unique.values():
            item = json.loads(row["data"])
            if (skip or {}).get(item["id"]) == item["revision"]:
                continue
            if item["category"] in excluded_cats:
                continue
            if conditional_rules:
                marker_text = fold_accents(" ".join([item["title"], *item["tags"], *item["aliases"]]))
                skip_by_rule = False
                for rule in conditional_rules:
                    if item["category"] == rule.get("category"):
                        markers = [fold_accents(m) for m in rule.get("markers", ())]
                        allow_if = [fold_accents(t) for t in rule.get("allow_if_tokens", ())]
                        if any(m in marker_text for m in markers) and not any(t in raw_tokens for t in allow_if):
                            skip_by_rule = True
                            break
                if skip_by_rule:
                    continue
            reasons = []
            score = 0
            if not tokens:
                reasons.append("分类或条件列表")
            elif query_norm == row["title"]:
                score += 100
                reasons.append("标题完全匹配")
            elif query_norm and query_norm in row["title"]:
                score += 65
                reasons.append("标题包含查询")
            if query_norm and any(fold_accents(alias) in query_norm for alias in item["aliases"] if fold_accents(alias)):
                score += 20
                reasons.append("别名匹配")
            title_matches = len(set(tokens) & set(terms(item["title"])))
            summary_matches = len(set(tokens) & set(terms(item["summary"])))
            tags = len(set(tokens) & set(terms(" ".join(item["tags"] + item["entities"] + item["keywords"]))))
            matches = sum(f" {token} " in row["tokens"] for token in tokens)
            if tokens and not reasons and not (matches >= 2 or len(tokens) <= 3 or tags):
                continue
            if title_matches:
                reasons.append("标题词项")
            if summary_matches:
                reasons.append("摘要词项")
            if tags:
                reasons.append("标签或实体")
            if not reasons:
                reasons.append("全文词项")
            score += 4 * title_matches + 2 * summary_matches + 3 * tags + 2 * matches + min(20, abs(row["rank"]))
            score += {"user_approved": 9, "verified": 6, "unverified": -1, "draft": -4}.get(item["status"], 0)
            score += {
                "permanent_spec": 7, "user_confirmed": 6, "technical_verified": 4,
                "historical_measurement": 1, "sample_parameter": 0, "ai_inferred": -2,
            }.get(item.get("provenance", ""), 0)
            score += {"decision": 5, "chapter": 4, "failure": 1}.get(item["type"], 0)
            if item["category"] in preferred_cats:
                score += preferred_cats[item["category"]]
                reasons.append("模块匹配")
            if branch and item["git_branch"]:
                score += 2 if branch == item["git_branch"] else -3
            if base and item["git_base_commit"] == base:
                score += 4
            if scope and item["scope"] == scope != "project":
                score += 3
            validity = item.get("validity") or row["validity"]
            results.append({key: item.get(key, "") for key in
                ("id", "title", "summary", "tags", "status", "verification", "revision", "type", "category",
                 "provenance", "knowledge_key", "identity_state")}
                | {"validity": validity,
                   "verified": item["status"] in {"verified", "user_approved"} and validity == "valid",
                   "score": round(score, 2), "path": row["path"], "reason": reasons, "section": "摘要与相关小节",
                   "_hash": row["hash"]})
        selected = []
        hashes = set()
        history_count = Counter()
        for item in sorted(results, key=lambda hit: (-hit["score"], hit["title"], hit["id"])):
            digest = item.pop("_hash")
            if digest in hashes:
                continue
            if item["type"] not in KNOWLEDGE:
                if history_count[item["category"]] >= 3:
                    continue
                history_count[item["category"]] += 1
            selected.append(item)
            hashes.add(digest)
            if len(selected) == limit:
                break
        return selected

    def duplicates(self, record):
        relevant = """d.category=? AND d.type=? AND d.scope=?
            AND d.status NOT IN ('deprecated','superseded','conflicted') AND d.id<>?"""
        params = (record["category"], record["type"], record["scope"], record["id"])
        title = norm(record["title"])
        aliases = {norm(value) for value in record["aliases"] if norm(value)}
        titles = [title, *sorted(aliases)]
        rows = list(self.db.execute(f"""SELECT d.data FROM docs d WHERE {relevant}
            AND (d.hash=? OR d.title IN ({','.join('?' for _ in titles)}))""",
            (*params, record["content_hash"], *titles)))
        knowledge_key = record.get("knowledge_key", "")
        if knowledge_key:
            # Cross-category conflict check: changing title/category/aliases cannot bypass same knowledge_key
            rows += self.db.execute(
                """SELECT d.data FROM docs d WHERE d.knowledge_key=?
                   AND d.status NOT IN ('deprecated','superseded','conflicted')
                   AND d.validity NOT IN ('deprecated','superseded','conflicted','historical')
                   AND d.id<>?""",
                (knowledge_key, record["id"]),
            ).fetchall()
        if record["type"] in KNOWLEDGE:
            keywords = query_terms(record["title"] + " " + record["summary"], ())
            if self.fts and keywords:
                rows += self.db.execute(f"""SELECT d.data FROM fts JOIN docs d ON d.rowid=fts.rowid
                    WHERE {relevant} AND fts MATCH ? ORDER BY bm25(fts,0,10,3,1) LIMIT 100""",
                    (*params, " OR ".join(f'"{token}"' for token in keywords))).fetchall()
            elif not self.fts:
                rows += self.db.execute(f"SELECT d.data FROM docs d WHERE {relevant}", params).fetchall()
        results = []
        seen = set()
        supersedes = set(record.get("supersedes", []))
        rec_branch = record.get("git_branch", "")
        rec_scope = record.get("scope", "project")
        for row in rows:
            item = json.loads(row["data"])
            if item["id"] in seen or item["id"] in supersedes:
                continue
            seen.add(item["id"])
            item_key = item.get("knowledge_key", "")
            key_match = bool(knowledge_key and item_key == knowledge_key and (
                item.get("scope", "project") == rec_scope or item.get("scope", "project") == "project" or rec_scope == "project"
            ) and (
                not rec_branch or not item.get("git_branch", "") or item.get("git_branch", "") == rec_branch
            ))
            exact = item["content_hash"] == record["content_hash"]
            topic = key_match or norm(item["title"]) in titles or title in {norm(value) for value in item["aliases"]}
            score = similarity(item["title"] + " " + item["summary"], record["title"] + " " + record["summary"])
            if exact or topic or score >= .58:
                results.append({"id": item["id"], "title": item["title"], "revision": item["revision"],
                                "knowledge_key": item_key, "key_match": key_match,
                                "exact": exact, "topic": topic, "similarity": round(score, 3)})
        return sorted(results, key=lambda item: (not item["exact"], not item["key_match"], not item["topic"], -item["similarity"]))[:20]
