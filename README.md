# Revision Memory

An HCI writing prototype for scientific manuscripts. Select a sentence, choose a reviewer profile, and inspect a proposed revision alongside its rationale and supporting evidence. Accept replaces the selection, Copy copies the proposal, Reject dismisses it, and Undo restores the original text.

## Run locally

Use Python 3.11 or later on Linux or macOS. From the root of this repository:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
RM_PROVIDER=mock python -m uvicorn app.main:app --host 127.0.0.1 --port 8787 --workers 1
```

Open **http://127.0.0.1:8787**. At first startup the server creates a random app token in `.runtime/access-token`. Copy it into **App token** to unlock the writing desk. This local token is separate from any model-provider credential. The mock demo runs without an API key or inference charges.

**Try it:** Open **Reviewer library → Load demo → An averaged measurement → Load passage**. Click **Polish selection**, inspect the diff, and expand **View historical evidence** under the rule. Click **Accept**, then **Undo last change**. Try **A missing definition** with Prof P to see a request for clarification. Mock mode uses prepared responses for the supplied examples.

## Code structure

| Path | Role |
|---|---|
| `app/main.py` | FastAPI entry point. Serves the interface, authenticates API requests, validates selections and coordinates one polishing request at a time. |
| `app/runtime.py` | Reads environment settings, creates the app token and defines service errors. |
| `app/knowledge.py` | Loads reviewer profiles and linked examples, checks references and selects relevant rules for a passage. |
| `app/provider.py` | Implements the local mock and the OpenAI Responses API adapter. |
| `app/integrity.py` | Checks browser selection offsets, protects supported citations and math, validates the proposed change and computes the diff. |
| `static/` | Browser interface. `index.html` and `style.css` define the layout; `app.js` manages the draft and actions; `records.js` renders rules and evidence. Local fonts include their licenses. |
| `knowledge/` | Manifest, two sample profiles, JSONL evidence and source indexes. Each rule links to its supporting record by ID. |
| `schemas/` | JSON Schema contracts for profiles, evidence, editing requests and model responses. |
| `prompts/runtime_polish.txt` | Instructions for generating a constrained revision. |
| `fixtures/demo_cases.json` | Five selectable sample passages and their target selections. |
| `requirements.txt` | Python runtime dependencies. |

The course video uses a private collection of historical edits. This source edition includes two **synthetic** examples: an observed-style before/after pair for Prof Z and an illustrative review comment for Prof P. They demonstrate the same editing and attribution workflow without distributing the reviewers’ manuscripts.

## Optional live generation

Stop the mock server with Ctrl+C. In the activated environment, enter your own key at the hidden Bash prompt and choose a model available to your project that supports Responses structured outputs:

```bash
read -rs -p "OpenAI API key: " OPENAI_API_KEY; echo
export OPENAI_API_KEY
export RM_MODEL=gpt-4.1-mini
RM_PROVIDER=openai python -m uvicorn app.main:app --host 127.0.0.1 --port 8787 --workers 1
```

A live Polish action sends the selected passage, nearby context and relevant rule instructions to the provider. Evidence browsing and draft editing run locally. Refreshing the tab clears the in-memory draft. Stop the service and run `unset OPENAI_API_KEY` when finished.
