# facts-stick-ci

A copy of the macOS and Linux parts of the **facts.** offline AI stick, made only
to run them on GitHub's free hosted machines.

The real product is a flash drive with a 4.68 GB model, six Kiwix ZIM files and
the `kiwix-serve` and `llama.cpp` binaries for each system. This repository does
not contain any of that. It contains the code and the launchers, and the workflow
downloads a small engine and a small archive at run time.

## What really runs here

`.github/workflows/platforms.yml` starts the launcher three times, on three
GitHub-hosted runners:

| Job | System | Launcher |
|---|---|---|
| `ubuntu-latest` | Linux x86_64 | `start.sh` |
| `macos-15-intel` | Intel Mac | `start.command` |
| `macos-15` | Apple silicon Mac | `start.command` |

The runner labels are the ones GitHub supports now: the old `macos-13`
(retired September 2025) and `macos-14` (retired 2 November 2026) labels no
longer start a machine. They are the same two kinds of Mac.

Each job does the same four things, and fails if any of them is not true:

1. `bash <launcher> --probe` — the launcher must find `kiwix-serve`,
   `llama-server`, a model and a ZIM file.
2. `bash <launcher> --no-browser --port 8231` — the app must come up and
   `/api/health` must answer, and the chat page must be served.
3. One real question, `Where is Mount Fuji?`, must come back from `/api/chat`
   with an answer that names Mount Fuji, with at least one source article, and
   not with a refusal.
4. A polite stop (SIGTERM, as Ctrl+C or a closed terminal sends) must leave no
   `server.py`, `kiwix-serve` or `llama-server` process behind, and must close
   the port.

## The small model is only for the test

The jobs download **Qwen2.5-1.5B-Instruct Q4_K_M** (about 1.1 GB) and one small
ZIM, **Wikivoyage English** (about 260 MB). The stick itself ships a 4.68 GB
model and six ZIM files. A 0.5B model was tried first: it refused to answer even
when the article held the answer, so it proved nothing about the app.

The small model is there to prove that the program starts, serves a page, reaches
its two local servers and answers from the archive on that system. It says
nothing about answer quality. Do not read the answers here as a measure of the
product.

## What is in this repository

```
server.py                     the whole app (Python standard library only)
web/index.html                the chat page
start.sh                      Linux launcher
start.command                 macOS launcher
start.bat                     Windows launcher (kept for reference, not tested here)
tests/acceptance_test.py      the product's own acceptance test (needs the real stick)
tests/ci_platform_test.py     the small probe / wait / ask / stop checks the workflow uses
.github/workflows/platforms.yml
```

### What is deliberately not here

No model weights, no ZIM files, no engine binaries, no keys, no tokens, no
personal data, no drive paths and no user information. Everything heavy is
downloaded by the workflow from the public releases of
[llama.cpp](https://github.com/ggml-org/llama.cpp/releases),
[kiwix-tools](https://download.kiwix.org/release/kiwix-tools/) and
[Kiwix ZIM](https://download.kiwix.org/zim/), plus the model from
[Hugging Face](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF).

## Why this repository is public

macOS runners are free only for public repositories. That is the only reason.
There is nothing private in it.

## Why this copy of `server.py` is not the stick's file, word for word

Three defects that the run on a real Linux machine and on this desk showed. Each
fix is small and marked in the file with a comment:

1. **Book name.** `Stack.books()` takes the ZIM file name, but kiwix gives a ZIM
   its own name: `wikivoyage_en_all_nopic_2026-09.zim` is served from
   `/content/wv/`. Every `/content/<name>/<page>` link built from the file name
   answered 404, so the search found articles and then threw all of them away.
2. **One pack only.** `_fetch_copies()` kept only books with `wikipedia_en` in
   the name. On a drive with one pack (Wikivoyage, Stack Exchange) that is no
   book at all, so every question was refused. It now falls back to the pack the
   search hit came from.
3. **Empty answer.** When the grounded retry returned only a `SOURCE:` line, the
   cleanup removed it and the API answered with an empty string. The retry now
   asks for the article text alone, and an answer that would come out empty is
   replaced with "I do not know."

## Licences

`server.py` and the launchers follow the stick's own licences. `kiwix-serve` is
GPL-3.0, llama.cpp is MIT, the ZIM content is CC BY-SA, and the Qwen model is
Apache 2.0. The workflow downloads those files; it does not republish them.
