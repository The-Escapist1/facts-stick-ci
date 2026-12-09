#!/usr/bin/env python3
"""facts. offline assistant - one local server for Windows, macOS and Linux.

It starts kiwix-serve (offline Wikipedia) and llama-server (the model), serves a
chat page on 127.0.0.1, and gives the model one tool: lookup_wikipedia.

Only the Python standard library is used, so the same file runs everywhere.
Nothing is written outside the drive. No admin rights are needed.
"""

import argparse
import html
import json
import os
import platform
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.abspath(__file__))
SYSTEM_PROMPT = (
    "You are the assistant on this flash drive. You answer from the offline "
    "Wikipedia copy on the drive, never from invention.\n"
    "You have one tool:\n"
    '    CALL lookup_wikipedia("search words")\n'
    "Rules:\n"
    "1. For a question about the world, call the tool first and stop there. "
    "Write the call alone on the last line, with no text before or after it.\n"
    "2. Call the tool at most once per question. Never repeat a lookup.\n"
    "3. The tool result holds ARTICLE blocks. Each block has a Title line and a "
    "Text line. The Text line is the article body: answer from it, not from the "
    "title. Answer in three sentences or fewer, then put one last line: "
    "SOURCE: <article title>\n"
    "4. Use only what the Text line says. If the answer or a detail it asks "
    "for (a number, a code, a name) is not there, say plainly that the article "
    "does not give it. Never fill a gap from memory.\n"
    "5. Never invent a fact, a number or a name. Keep answers short and plain.\n"
    "Example of the tool call, for the question \"what is the capital of France\":\n"
    'CALL lookup_wikipedia("capital of France")\n'
    "Then, when the article text arrives, answer and end with: SOURCE: France"
)
QUESTION_RE = re.compile(
    r"^\s*(what|why|how|who|whom|whose|when|where|which|is|are|was|were|"
    r"do|does|did|can|could|should|would|will|tell me|explain|describe)\b", re.I)
FOLLOWUP_PROMPT = (
    " The article text for this subject is already in this conversation. "
    "Answer from it and do not call the tool, unless the user clearly asks "
    "about a different subject."
)
NO_ANSWER = "I do not know."
RETRY_PROMPT = (
    "You answer a question from text that is given to you. Use only that text. "
    "Write one or two sentences. Copy the words of the text that answer the "
    "question, then say it in your own words. If the text does not contain the "
    "answer, reply with exactly: I do not know."
)
MAX_TOOL_CALLS = 2
MAX_TOKENS = 420
TEMPERATURE = 0.2
ARTICLE_CHARS = 6000          # what a fetched page is cut to
FIRST_ARTICLE_CHARS = 4000    # body of the best article, given to the model
OTHER_ARTICLE_CHARS = 1000    # body of the next articles
HISTORY_ARTICLE_CHARS = 2500  # what stays in the conversation for follow-ups
RETRY_CHARS = 700             # lead of the article for the focused retry
SEARCH_RESULTS = 3
STOPWORDS = {"what", "which", "who", "whom", "whose", "when", "where", "why",
             "how", "is", "are", "was", "were", "the", "a", "an", "of", "in",
             "on", "at", "to", "for", "and", "or", "it", "its", "this", "that",
             "do", "does", "did", "can", "could", "would", "should", "i", "my",
             "me", "you", "your", "we", "our", "they", "them", "he", "she"}


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def host_platform():
    """Return windows, macos-arm64, macos-x64 or linux."""
    forced = os.environ.get("FACTS_PLATFORM", "").strip()
    if forced:
        return forced
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos-arm64" if platform.machine() in ("arm64", "aarch64") else "macos-x64"
    return "linux"


def exe(name, plat=None):
    plat = plat or host_platform()
    return name + ".exe" if plat.startswith("win") else name


class _Text(HTMLParser):
    SKIP = {"script", "style", "sup", "table"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in ("p", "div", "br", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw):
    p = _Text()
    try:
        p.feed(raw)
    except Exception:
        pass
    text = html.unescape("".join(p.parts))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def http_json(url, payload=None, timeout=30):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def http_text(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "facts-drive/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def wait_for(url, seconds, label):
    end = time.time() + seconds
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status < 500:
                    return True
        except Exception:
            time.sleep(0.4)
    print("[warn] %s did not answer at %s" % (label, url), flush=True)
    return False


def words(text):
    return set(w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]+", text or ""))


def tidy(raw, title=""):
    """Turn a kiwix page into clean body text.

    The page starts with the title two or three times and many blank lines, and
    it ends with a category list and a footer. A small model reads that as an
    empty article and refuses, so all of it is removed here.
    """
    text = raw or ""
    cut = len(text)
    for marker in ("Hidden categories:", "This page is issued from Wikipedia",
                   "Retrieved from", "Categories:", "\nReferences\n"):
        i = text.find(marker)
        if 200 < i < cut:
            cut = i
    text = text[:cut]
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    while lines and (len(lines[0]) <= 2 or
                     (title and lines[0].lower() == title.strip().lower())):
        lines.pop(0)
    body = " ".join(lines)
    if title:
        # the heading is often printed twice in a row at the top
        body = re.sub(r"^(?:%s\s+){2,}" % re.escape(title.strip()),
                      title.strip() + " ", body, flags=re.I)
    return re.sub(r"\s+", " ", body).strip()


def best_window(text, asked, size=FIRST_ARTICLE_CHARS):
    """The part of a long article that talks about the question.

    A page can be 80,000 characters, and the first 4,000 may not hold the code
    or the number that the question asks for. This takes the sentences with the
    most question words instead.
    """
    if len(text) <= size or not asked:
        return text[:size]
    sents = re.split(r"(?<=[.!?])\s+", text)
    best_start, best_hits = 0, -1
    for i in range(len(sents)):
        chunk, j = sents[i], i
        while j + 1 < len(sents) and len(chunk) < size:
            j += 1
            chunk += " " + sents[j]
        hits = len(asked & words(chunk[:size]))
        if hits > best_hits:
            best_start, best_hits = i, hits
    return " ".join(sents[best_start:]).strip()[:size]


def evidence(found, first=FIRST_ARTICLE_CHARS, rest=OTHER_ARTICLE_CHARS, asked=None):
    """Plain text of every article, best one first and with the longest body."""
    parts = []
    for i, art in enumerate(found, 1):
        body = art["text"][:first]
        parts.append("ARTICLE %d\nTitle: %s\nURL: %s\nText: %s"
                     % (i, art["title"], art["url"], body))
    return "\n\n".join(parts)


def tool_result_text(query, block, again=False, definition=False):
    if definition:
        block += ("\n\nThis question asks what something is. Start your answer with "
                  "the first sentence of ARTICLE 1, word for word, then say it "
                  "again in your own words.")
    return ("TOOL RESULT for lookup_wikipedia(%r). The Text lines below are copied "
            "from the archive.\n\n%s\n\n"
            "%s the last question from those Text lines. Use only that text: do "
            "not add a number, a code or a name that is not in it. If a detail "
            "is missing, say the article does not give it. "
            "Name the article you used on its own last line: SOURCE: <title>. "
            "If the text answers nothing at all, reply with exactly: %s"
            % (query, block, "Answer again" if again else "Answer", NO_ANSWER))


# --------------------------------------------------------------------------- #
# the stack: kiwix-serve + llama-server
# --------------------------------------------------------------------------- #

class Stack:
    def __init__(self, opts):
        self.opts = opts
        self.platform = host_platform()
        self.bin_dir = os.path.join(ROOT, "bin", self.platform)
        self.zim_dir = os.path.join(ROOT, "wiki", "zim")
        self.model = opts.model or self._default_model()
        self.procs = []
        self.kiwix_port = None
        self.llama_port = None
        self.log_lines = []
        self._log_lock = threading.Lock()

    # -- paths ------------------------------------------------------------- #
    def _default_model(self):
        models = os.path.join(ROOT, "models")
        if os.path.isdir(models):
            for name in sorted(os.listdir(models)):
                if name.lower().endswith(".gguf"):
                    return os.path.join(models, name)
        return os.path.join(models, "model.gguf")

    def zims(self):
        if not os.path.isdir(self.zim_dir):
            return []
        return [os.path.join(self.zim_dir, n) for n in sorted(os.listdir(self.zim_dir))
                if n.lower().endswith(".zim")]

    def probe(self):
        kiwix = os.path.join(self.bin_dir, exe("kiwix-serve", self.platform))
        llama = os.path.join(self.bin_dir, exe("llama-server", self.platform))
        return {
            "platform": self.platform,
            "python": sys.executable,
            "python_version": platform.python_version(),
            "bin_dir": self.bin_dir,
            "kiwix_serve": kiwix,
            "kiwix_serve_exists": os.path.isfile(kiwix),
            "llama_server": llama,
            "llama_server_exists": os.path.isfile(llama),
            "model": self.model,
            "model_exists": os.path.isfile(self.model),
            "zim_count": len(self.zims()),
            "zims": [os.path.basename(z) for z in self.zims()],
            "free_port": free_port(),
        }

    # -- start / stop ------------------------------------------------------ #
    def _spawn(self, cmd, cwd):
        print("[start] %s" % " ".join('"%s"' % c if " " in c else c for c in cmd), flush=True)
        p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, bufsize=1,
                             universal_newlines=True)
        self.procs.append(p)

        def pump():
            try:
                for line in p.stdout:
                    with self._log_lock:
                        self.log_lines.append(line.rstrip())
                        del self.log_lines[:-400]
            except Exception:
                pass

        threading.Thread(target=pump, daemon=True).start()
        return p

    def start_kiwix(self):
        binary = os.path.join(self.bin_dir, exe("kiwix-serve", self.platform))
        if not os.path.isfile(binary):
            raise SystemExit("[error] kiwix-serve is missing from bin/%s" % self.platform)
        zims = self.zims()
        if not zims:
            raise SystemExit("[error] no .zim file in wiki/zim")
        self.kiwix_port = self.opts.kiwix_port or free_port()
        cmd = [binary, "--port", str(self.kiwix_port), "--address", "127.0.0.1"] + zims
        self._spawn(cmd, self.zim_dir)
        ok = wait_for("http://127.0.0.1:%d/" % self.kiwix_port, 180, "kiwix-serve")
        if not ok:
            raise SystemExit("[error] kiwix-serve did not start. Check bin/%s." % self.platform)

    def start_model(self):
        binary = os.path.join(self.bin_dir, exe("llama-server", self.platform))
        if not os.path.isfile(binary):
            raise SystemExit("[error] llama-server is missing from bin/%s" % self.platform)
        if not os.path.isfile(self.model):
            raise SystemExit("[error] model file missing: %s" % self.model)
        self.llama_port = self.opts.llama_port or free_port()
        threads = max(2, (os.cpu_count() or 4) - 2)
        cmd = [binary, "-m", self.model, "--host", "127.0.0.1",
               "--port", str(self.llama_port), "-c", str(self.opts.ctx),
               "-ngl", str(self.opts.gpu_layers), "--threads", str(threads)]
        self._spawn(cmd, ROOT)
        ok = wait_for("http://127.0.0.1:%d/health" % self.llama_port,
                      self.opts.load_timeout, "llama-server")
        if not ok:
            raise SystemExit("[error] the model did not load. See the log above.")
        print("[ok] model ready on port %d" % self.llama_port, flush=True)

    def stop(self):
        for p in reversed(self.procs):
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass
        end = time.time() + 8
        for p in self.procs:
            try:
                p.wait(timeout=max(0.1, end - time.time()))
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        self.procs = []

    # -- kiwix api --------------------------------------------------------- #
    ITEM_RE = re.compile(r"<item>\s*<title>(.*?)</title>\s*<link>(.*?)</link>(.*?)</item>",
                         re.S | re.I)
    DESC_RE = re.compile(r"<description>(.*?)</description>", re.S | re.I)

    def _search_xml(self, query, pages):
        url = ("http://127.0.0.1:%d/search?pattern=%s&format=xml&pageLength=%d"
               % (self.kiwix_port, urllib.parse.quote_plus(query), pages))
        try:
            return http_text(url, timeout=40)
        except Exception as exc:
            print("[warn] kiwix search failed: %s" % exc, flush=True)
            return ""

    def books(self):
        """Book ids = ZIM file names without the .zim suffix."""
        return [os.path.splitext(os.path.basename(z))[0] for z in self.zims()]

    @staticmethod
    def content_words(query):
        return [w for w in re.findall(r"[A-Za-z][A-Za-z0-9'-]+", query or "")
                if w.lower() not in STOPWORDS and len(w) > 2]

    def _direct(self, word, tried):
        """Try <book>/<Word> in each book. Return the fullest copy found."""
        title = word[:1].upper() + word[1:]
        link_word = urllib.parse.quote(title.replace(" ", "_"))
        best = None
        for book in self.books():
            link = "/content/%s/%s" % (book, link_word)
            if link in tried:
                continue
            tried.add(link)
            art = self.article(link, title)
            if art and (best is None or len(art["text"]) > len(best["text"])):
                best = art
        return best

    # -- article choice ---------------------------------------------------- #
    def _fetch_copies(self, link, title):
        """Read every Wikipedia copy of one article. Keep the fullest text.

        The quote and travel packs are not sources while a Wikipedia pack is on
        the drive. A drive that holds one pack only (Wikivoyage, Stack
        Exchange) answers from that pack, instead of finding nothing at all.
        """
        rest = link.split("/content/", 1)[-1].split("/", 1)[-1]
        books = [b for b in self.books() if "wikipedia_en" in b] or self.books()
        best = None
        for book in books:
            art = self.article("/content/%s/%s" % (book, rest), title)
            if art and (best is None or len(art["text"]) > len(best["text"])):
                best = art
        return best

    @staticmethod
    def _score(art, asked):
        """How well one page answers this question.

        The title counts, then the first 1500 characters. Lists, disambiguation
        pages and portals are pushed down.
        """
        title = art["title"].strip()
        low = title.lower()
        tw = words(title)
        head = art["text"][:1500].lower()
        head_hits = len(asked & words(head))
        score = 10.0 * len(tw & asked) + 4.0 * head_hits
        if asked and head_hits >= max(2, len(asked) - 1):
            score += 10          # the opening lines cover the whole question
        if re.match(r"(list of|lists of|index of|outline of|timeline)", low):
            score -= 8
        if "may refer to" in head or "disambiguation" in head[:300]:
            score -= 10
        if low.startswith(("category:", "portal:", "template:", "wikimedia:")):
            score -= 8
        score -= 0.5 * max(0, len(tw) - 2)
        return score

    @staticmethod
    def _names(query):
        """Names in the question: 'Mount Washington', 'HICAS', 'Vanuatu'."""
        toks = re.findall(r"[A-Za-z][A-Za-z0-9'.-]*", query or "")
        runs, cur = [], []
        for i, t in enumerate(toks):
            if (t[0].isupper() or t.isupper()) and i > 0:
                cur.append(t)
            else:
                if cur:
                    runs.append(" ".join(cur))
                cur = []
        if cur:
            runs.append(" ".join(cur))
        return [r for r in runs if len(r) > 2]

    def search(self, query, limit=SEARCH_RESULTS):
        """Return [{title, url, text}] - the pages that answer this question.

        1. A name in the question is tried as an exact title first.
        2. The full-text hits are shortlisted, and the opening of each page is
           read and scored against the question words. The best page wins, not
           the first hit.
        3. If the best page is only loosely related, one more search runs on
           the name alone. If that also misses, nothing is returned, and the
           assistant refuses instead of answering from the wrong page.
        """
        key = self.content_words(query)
        asked = set(w.lower() for w in key)
        pool, order = {}, []
        for pattern in dict.fromkeys(p for p in (query, " ".join(key),
                                                 " ".join(reversed(key))) if p.strip()):
            for it in self._parse_items(self._search_xml(pattern, 12)):
                if it["link"] not in pool:
                    pool[it["link"]] = it
                    order.append(it)

        def rank(it):
            """How well the title fits the question. Kiwix order breaks ties."""
            tw = words(it["title"])
            low = it["title"].strip().lower()
            score = 15.0 * len(tw & asked)
            if low in asked:
                score += 6
            if not (tw & asked):
                score -= 10
            score -= 0.6 * max(0, len(tw) - 2)
            if re.match(r"lists? of\b", low):
                score -= 10
            return score

        order.sort(key=rank, reverse=True)
        out, used_titles = [], set()

        def take(it):
            """Read every copy of the article and keep the fullest text."""
            title = it["title"].strip().lower()
            if title in used_titles:
                return
            best = self._fetch_copies(it["link"], it["title"])
            if best:
                used_titles.add(title)
                out.append(best)

        # A plain article for a word in the question ("Sky") is worth one slot
        # when the search hits cover only one word of the question.
        cover = max((len(words(it["title"]) & asked) for it in order[:5]), default=0)
        reserve = 1 if (order and len(asked) >= 2 and cover < 2) else 0

        for it in order:
            if len(out) >= limit - reserve:
                break
            take(it)

        if reserve:
            for w in reversed(key[:3]):
                art = self._direct(w, used_titles)
                if not art:
                    continue
                other = asked - {w.lower()}
                if other and len(other & words(art["text"])) < min(2, len(other)):
                    continue
                used_titles.add(art["title"].strip().lower())
                out.append(art)
                break

        for it in order:
            if len(out) >= limit:
                break
            take(it)
        return out

    def _parse_items(self, xml):
        out = []
        for m in self.ITEM_RE.finditer(xml or ""):
            title = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
            link = html.unescape(m.group(2)).strip()
            dm = self.DESC_RE.search(m.group(3))
            desc = html_to_text(dm.group(1)) if dm else ""
            if title and link.startswith("/content/"):
                out.append({"title": title, "link": link, "desc": desc})
        return out

    def article(self, link, title):
        url = "http://127.0.0.1:%d%s" % (self.kiwix_port, link)
        try:
            raw = http_text(url, timeout=40)
        except Exception as exc:
            print("[warn] article fetch failed: %s" % exc, flush=True)
            return None
        text = tidy(html_to_text(raw), title)
        if len(text) < 80:
            return None
        return {"title": title, "url": url, "text": text[:ARTICLE_CHARS]}


# --------------------------------------------------------------------------- #
# the model + the tool loop
# --------------------------------------------------------------------------- #

CALL_RE = re.compile(r'lookup_wikipedia\s*\(\s*(?:"([^"]*)"|\'([^\']*)\'|([^)]*))\s*\)', re.I)


class Brain:
    def __init__(self, stack):
        self.stack = stack
        self.sessions = {}
        self.had_sources = {}
        self.lock = threading.Lock()

    def complete(self, messages):
        url = "http://127.0.0.1:%d/v1/chat/completions" % self.stack.llama_port
        payload = {
            "model": "local",
            "messages": messages,
            "temperature": TEMPERATURE,
            "max_tokens": MAX_TOKENS,
            "stream": False,
        }
        data = http_json(url, payload, timeout=600)
        return data["choices"][0]["message"]["content"] or ""

    @staticmethod
    def find_call(text):
        m = CALL_RE.search(text or "")
        if not m:
            return None
        q = next((g for g in m.groups() if g), "").strip().strip('"\'')
        return q or None

    def ask(self, session_id, message):
        with self.lock:
            history = list(self.sessions.get(session_id, []))

        prompt = SYSTEM_PROMPT
        if self.had_sources.get(session_id):
            prompt += FOLLOWUP_PROMPT
        messages = [{"role": "system", "content": prompt}] + history + \
                   [{"role": "user", "content": message}]
        tool_calls = []
        sources = []
        answer = ""
        kept = ""          # article text that stays in the conversation
        last_found = []     # articles of the last lookup

        for _ in range(MAX_TOOL_CALLS + 1):
            reply = self.complete(messages)
            query = self.find_call(reply)
            if not query:
                answer = self._clean(reply)
                break
            if len(tool_calls) >= MAX_TOOL_CALLS:
                answer = NO_ANSWER
                break
            tool_calls.append({"tool": "lookup_wikipedia", "query": query})
            found = self.stack.search(query)
            tool_calls[-1]["hits"] = len(found)
            if not found:
                answer = NO_ANSWER
                break
            sources = [{"title": f["title"], "url": f["url"]} for f in found]
            last_found = found
            self.had_sources[session_id] = True
            asked = set(w.lower() for w in self.stack.content_words(query))
            block = evidence(found, asked=asked)
            kept = tool_result_text(query, evidence(found, first=HISTORY_ARTICLE_CHARS,
                                                    rest=600, asked=asked))
            definition = bool(re.match(r"\s*(what|who)\s+(is|are|was|were)\b",
                                       message, re.I))
            messages = messages + [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": tool_result_text(query, block,
                                                              definition=definition)},
            ]

        if not answer.strip():
            answer = NO_ANSWER

        # Safety net: on the first turn of a session, a factual question must not
        # be answered from the model's memory. If the model skipped its tool, the
        # server does the lookup and asks again with the article text. The call is
        # marked "automatic" so it is clear the server made it, not the model.
        if (not tool_calls and not self.had_sources.get(session_id)
                and QUESTION_RE.match(message) and answer.strip() != NO_ANSWER):
            found = self.stack.search(message)
            if not found:
                # The archive cannot answer this. Say so instead of using memory.
                tool_calls.append({"tool": "lookup_wikipedia", "query": message,
                                   "hits": 0, "automatic": True})
                answer = NO_ANSWER
            if found:
                tool_calls.append({"tool": "lookup_wikipedia", "query": message,
                                   "hits": len(found), "automatic": True})
                sources = [{"title": f["title"], "url": f["url"]} for f in found]
                last_found = found
                self.had_sources[session_id] = True
                asked = set(w.lower() for w in self.stack.content_words(message))
                block = evidence(found, asked=asked)
                kept = tool_result_text(message, evidence(found, first=HISTORY_ARTICLE_CHARS,
                                                          rest=600, asked=asked))
                # Ask again with the article text alone. Continuing the
                # conversation made the model reply with only its SOURCE line,
                # because it had already answered in the previous turn.
                grounded = [
                    {"role": "system", "content": RETRY_PROMPT},
                    {"role": "user", "content":
                        "Question: %s\n\nArticle: %s\nText: %s\n\n"
                        "Answer in one or two sentences, from the Text only. "
                        "Then a last line: SOURCE: %s"
                        % (message, found[0]["title"],
                           found[0]["text"][:RETRY_CHARS], found[0]["title"])},
                ]
                try:
                    retry = self._clean(self.complete(grounded))
                    if self._body(retry):
                        answer = retry
                    else:
                        print("[warn] the grounded retry had no answer text",
                              flush=True)
                except Exception as exc:
                    print("[warn] grounding retry failed: %s" % exc, flush=True)

        # The model sometimes refuses although the archive gave it the text.
        # Ask once more with only the best article and no tool instructions.
        if last_found and "do not know" in answer.lower():
            try:
                retry = self._clean(self.complete([
                    {"role": "system", "content": RETRY_PROMPT},
                    {"role": "user", "content":
                        "Question: %s\n\nArticle: %s\nText: %s\n\n"
                        "Answer in two sentences. The first sentence must be "
                        "the first sentence of the text, word for word. The "
                        "second is the answer in your own words. Then a last "
                        "line: SOURCE: %s"
                        % (message, last_found[0]["title"],
                           last_found[0]["text"][:RETRY_CHARS],
                           last_found[0]["title"])},
                ]))
                if retry and self._body(retry) and "do not know" not in retry.lower():
                    answer = retry
                    print("[retry] answered from %r" % last_found[0]["title"],
                          flush=True)
            except Exception as exc:
                print("[warn] answer retry failed: %s" % exc, flush=True)

        # A reply that holds nothing but its SOURCE line must never turn the
        # answer into an empty string: the page shows an empty bubble.
        if not self._body(answer):
            answer = NO_ANSWER

        source_titles = re.findall(r"^SOURCE:\s*(.+)$", answer, re.M | re.I)
        answer = re.sub(r"^SOURCE:\s*.+$", "", answer, flags=re.M | re.I)
        if not source_titles:
            source_titles = re.findall(r"(?i)SOURCE:\s*([^\n]+)", answer)
        answer = re.sub(r"(?i)\s*SOURCE:\s*[^\n]*$", "", answer).strip()
        answer = re.sub(r"^SOURCE:\s*.+$", "", answer, flags=re.M | re.I).strip()
        if source_titles and sources:
            wanted = source_titles[0].strip().lower()
            for s in sources:
                if s["title"].lower() in wanted or wanted in s["title"].lower():
                    sources = [s] + [x for x in sources if x is not s]
                    break

        with self.lock:
            history.append({"role": "user", "content": message})
            if kept:
                # Keep the article text, not only the titles, so a follow-up
                # question ("who makes them?") can still be answered.
                history.append({"role": "user", "content": kept})
            history.append({"role": "assistant", "content": answer})
            if len(history) > 40:
                del history[:-40]
            self.sessions[session_id] = history

        return {"answer": answer, "sources": sources, "tool_calls": tool_calls}

    @staticmethod
    def _body(text):
        """The answer text with its SOURCE line(s) removed."""
        out = re.sub(r"^SOURCE:\s*.+$", "", text or "", flags=re.M | re.I)
        out = re.sub(r"(?i)\s*SOURCE:\s*[^\n]*$", "", out)
        out = re.sub(r"^SOURCE:\s*.+$", "", out, flags=re.M | re.I)
        return out.strip()

    @staticmethod
    def _clean(text):
        text = (text or "").strip()
        text = re.sub(r"</?tool_call>", "", text)
        return text.strip()


# --------------------------------------------------------------------------- #
# web server
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    brain = None

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            page = os.path.join(ROOT, "web", "index.html")
            try:
                with open(page, "r", encoding="utf-8") as fh:
                    self._send(200, fh.read(), "text/html")
            except OSError:
                self._send(500, "chat page missing", "text/plain")
        elif self.path.startswith("/api/health"):
            self._send(200, {"ok": True, "platform": host_platform()})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self.path.startswith("/api/chat"):
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._send(400, {"error": "bad json"})
            return
        message = (body.get("message") or "").strip()
        if not message:
            self._send(400, {"error": "empty message"})
            return
        session = body.get("session") or "default"
        try:
            self._send(200, self.brain.ask(session, message))
        except Exception as exc:
            self._send(500, {"error": str(exc)})


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main(argv=None):
    ap = argparse.ArgumentParser(description="facts. offline assistant")
    ap.add_argument("--port", type=int, default=0, help="chat page port (0 = pick a free one)")
    ap.add_argument("--kiwix-port", type=int, default=0)
    ap.add_argument("--llama-port", type=int, default=0)
    ap.add_argument("--model", default="")
    ap.add_argument("--ctx", type=int, default=8192)
    ap.add_argument("--gpu-layers", type=int, default=99)
    ap.add_argument("--load-timeout", type=int, default=300)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--probe", action="store_true", help="check paths and exit")
    opts = ap.parse_args(argv)

    stack = Stack(opts)
    if opts.probe:
        print(json.dumps(stack.probe(), indent=2))
        return 0

    print("facts. - offline assistant", flush=True)
    print("platform: %s  python: %s" % (stack.platform, platform.python_version()), flush=True)
    try:
        stack.start_kiwix()
        print("[ok] Wikipedia ready on port %d (%d ZIM files)"
              % (stack.kiwix_port, len(stack.zims())), flush=True)
        stack.start_model()
    except SystemExit as exc:
        print(exc, flush=True)
        stack.stop()
        return 1

    # A polite stop (SIGTERM from a script, Ctrl+Break, a closed terminal) must
    # take kiwix-serve and llama-server down with us, so nothing stays running.
    def _stop(signum, _frame):
        print("[stop] signal %d" % signum, flush=True)
        stack.stop()
        os._exit(0)

    for _name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        _sig = getattr(signal, _name, None)
        if _sig is not None:
            try:
                signal.signal(_sig, _stop)
            except Exception:
                pass

    port = opts.port or free_port()
    Handler.brain = Brain(stack)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = "http://127.0.0.1:%d/" % port
    print("READY %s" % url, flush=True)
    print("Open the chat page. Press Ctrl+C or close this window to stop everything.", flush=True)

    if not opts.no_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass

    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\n[stop] closing", flush=True)
    finally:
        httpd.server_close()
        stack.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
