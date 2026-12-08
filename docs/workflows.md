# Browser checks

Two GitHub workflows run the beer page in Chromium. Development uses the same three pytest commands on your machine. The Docker image installs `requirements.txt` only. Chromium stays on the developer machine and on the GitHub runner.

The app version is the `version=` argument of `FastAPI(...)` in `main.py`. A release tag is that same string, with no `v` prefix.

## The three suites

| Command | Marker | Zeus | LLM key | What it proves |
| --- | --- | --- | --- | --- |
| `python -m pytest tests` | | | | File contracts and mocked catalog calls. No browser. |
| `python -m pytest e2e` | unmarked | closed port | empty | The page, with `/api/*` answered by the test. |
| `python -m pytest e2e -m live` | `live` | your `ZEUS_URL` | empty | Beer list, facet results, and paging. |
| `python -m pytest e2e -m pour` | `pour` | your `ZEUS_URL` | required | Pour, a Duvel card, and the debug trace. |

`e2e/pytest.ini` adds `-m "not live and not pour"` for a plain `pytest e2e`. A command-line `-m` replaces that filter, so `-m live` runs only the live tests and `-m pour` runs only the Pour tests.

Browser options in that same file: Chromium, a trace kept on failure, a screenshot only on failure, output directory `e2e-results/`. That directory is gitignored.

### How the page is started

`e2e/conftest.py` is the switch.

*   `E2E_BASE_URL` set: use that origin. The fixture waits until `GET /healthz` returns `ok` and `beer`. This is how a release job drives the container on `http://127.0.0.1:8090`.
*   Otherwise the fixture picks a free port and runs `python main.py`.

`load_dotenv` keeps variables that are already set. The stubbed process sets the rows below before `main.py` starts, so they win over `.env`. The file on disk is unchanged.

| Variable | Stubbed value |
| --- | --- |
| `ZEUS_URL`, `ZEUS_CLIENT_URL` | `http://127.0.0.1:9` |
| `LLM_API_KEY`, `XAI_API_KEY`, `OPENAI_API_KEY` | empty |
| `ZEUS_CHAT_REQUESTS_DIR` | a temp directory |

Catalog sync then fails on the closed port and the process still serves the page. Live and Pour do not set those overrides. They use `ZEUS_URL` from the environment, then from `.env`.

The fixture waits up to 120 seconds for `/healthz`. Startup waits on catalog sync, so a slow Zeus counts against that wait.

### Stubbed suite

`e2e/test_page.py` installs a Playwright route before the page loads. `e2e/catalog.py` answers `/api/config`, `/api/beers`, `/api/breweries`, `/api/search`, and `/api/beer/{id}`. `e2e/trace_stub.js` is served in place of the CDN trace script, so this suite does not call the CDN.

The checks:

*   `/api/config` fills the host, the scope, and the kicker. With Pour off, the button and the box stay disabled and the ready line shows the missing-key reason. With Pour on, the ready line shows the stubbed Zeus version.
*   The beer list renders 24 cards. The subline is style and brewery. ABV is drawn for 8.5 and omitted for 0. Facet results count those styles. A facet button names the style and the count.
*   **All** clears the box and reloads the beer list. **Porter** puts that label in the box and calls `/api/search` with no `entity` parameter. **Pour** submits the box the same way. The question stays in the thread above the tiles.
*   `/search?q=Duvel` opens that search. `/?entity=brewery` still loads `/api/beers` and leaves the style chips visible. The page has no Beers or Breweries toggle.
*   **Next** requests `/api/beers` with `offset=24`. A later page with no total and `paging: false` hides the pager. That is the shape the app returns when page 2 repeats page 1.
*   `/?page=2` still loads the list when that payload says paging is off, and the pager stays hidden.
*   A result with no `name` shows `No beers matched.`
*   A tile with a beer id opens a lightbox with that beer and its brewery. A tile without an id does not call `/api/beer`. The lightbox does not add a trace card. Zero ABV, IBU, and SRM stay hidden.
*   `/?debug=true` shows the lightning toggle. The beer list does not add a trace card. Pour does, and `debug=true` stays on the search URL.
*   GitHub links to `https://github.com/Koten-ai-org/demo_beer_sample` from the top bar and from the line under the box.
*   At 1280px the card grid has four columns and the search row is horizontal. The main pane paints `hero.jpg` behind the tiles. At 390px the grid has one column and the search row stacks. The layout breaks at 640px.

### Live suite

`e2e/test_live.py` does not stub `/api/*`. The page calls the app, and the app calls Zeus.

*   The beer list shows at least one named card, the chips stay visible, and the section heading stays Beers.
*   Facet results show a style button, or the note that styles show up with the cards.
*   When **Next** is visible it is clicked and the next page must finish without an error line. When the catalog repeats page 1, the pager stays hidden.

A card-less response fails the test with the text of `#meta`.

### Pour suite

`e2e/test_pour.py` needs the process to report `pour_enabled: true`. The button stays disabled until `LLM_API_KEY`, `XAI_API_KEY`, or `OPENAI_API_KEY` is set, and the test fails on that.

*   The IPA chip writes `IPA` into the box and into the thread. The turn must finish as cards or as the empty state, with the chips still visible and no `Error:` line.
*   `Duvel` must render a card whose text includes Duvel, and the latest thread line is that question.
*   `What beers are made from fruits?` must finish with a non-empty lede. The lede is the `title` of the section heading and the text of `#answer`. Named cards are optional: this catalog turn can return the lede and zero cards.
*   `/?debug=true` loads the real CDN script. The lightning toggle is `#debug-toggle`. After the beer list and after **All**, `#debug-panel` keeps the class `is-hidden`. After Pour the panel opens, and `debug=true` remains on the URL.

Pour waits up to 180 seconds for a turn.

## Development

From this directory, once:

```bash
pip install -r requirements-dev.txt
python -m playwright install chromium
```

`requirements-dev.txt` installs the app requirements plus `pytest` and `pytest-playwright`. On each UI change:

```bash
python -m pytest tests
python -m pytest e2e
```

Run the Zeus suites when the public API on port 8080 is up:

```bash
python -m pytest e2e -m live
python -m pytest e2e -m pour
```

`python -m pytest e2e --headed` shows the browser. A failure writes a trace under `e2e-results/`. Open it with `python -m playwright show-trace` and the trace zip from that directory.

To drive a page that is already running, including a container:

```bash
E2E_BASE_URL=http://127.0.0.1:8090 python -m pytest e2e
```

## Pull requests and main

`.github/workflows/ci.yml` runs on a pull request and on a push to `main`. A newer push to the same ref cancels the older run. The workflow does not run for a tag. Tag pushes use the release workflow.

Both jobs use `ubuntu-latest` and Python 3.12, the same Python as the image. They install `requirements-dev.txt`.

| Job | Timeout | Steps |
| --- | --- | --- |
| `unit` | 15 minutes | `python -m pytest tests` |
| `ui` | 20 minutes | Install Chromium with OS dependencies, then `python -m pytest e2e` |

The browser cache is `~/.cache/ms-playwright`, keyed by the runner OS and the hash of `requirements-dev.txt`. A failed `ui` job uploads `e2e-results/` as the artifact `playwright-traces`.

The `ui` job is the stubbed suite. The runner has no Zeus and no LLM key.

## Release

`.github/workflows/release.yml` runs on every tag push. The `version` job reads `FastAPI(title="Beer catalog UI", version="...")` from `main.py` and fails when the tag is any other string. The `browser` job tags the image `demo-beer-sample:<version>` and builds it once.

The `secrets` job reads four repository secrets and writes two outputs. It does not print the values.

| Output | When it is `true` |
| --- | --- |
| `live` | `ZEUS_URL`, `ZEUS_USERNAME`, and `ZEUS_PASSWORD` are all non-empty |
| `pour` | `live` is true and `LLM_API_KEY` is non-empty |

`ZEUS_URL` has to be a public `:8080` URL the runner can open. A Zeus process on a laptop is not that URL.

`unit` starts after `version` succeeds. `browser` starts after `version` succeeds and `secrets` has finished. When `secrets` itself fails, `browser` still runs the stubbed image checks. The live and Pour steps stay skipped in that case.

### Browser job

Timeout 100 minutes. The runner installs Chromium, builds the image, and drives the page on `http://127.0.0.1:8090`.

The stubbed container is `beer-release-ui`. It publishes `8090:8090`. Its environment matches `.env.example` with an empty LLM key and `ZEUS_URL=http://127.0.0.1:9`, so catalog sync fails inside the container and Pour stays off. The job curls `/healthz` for up to 180 seconds. On a miss it prints `docker logs` and fails.

Playwright on the runner then runs the stubbed suite. That step is limited to 20 minutes:

```bash
E2E_BASE_URL=http://127.0.0.1:8090 python -m pytest e2e
```

The browser stubs `/api/*`, so this pass checks the image: the process binds `8090`, `/healthz` answers, and `static/` is in the image. A failure uploads `playwright-image-traces`. The container is removed before the Zeus suite.

When `secrets.live` is `true`, the job starts `beer-release-zeus` with `--network host` and passes `ZEUS_URL`, `ZEUS_USERNAME`, and `ZEUS_PASSWORD`. `LLM_API_KEY` is passed through when `secrets.pour` is `true`. Otherwise the container receives an empty key. Host networking lets the container open the same Zeus URL the runner can open. After `/healthz`, the live suite runs with a 20 minute limit:

```bash
E2E_BASE_URL=http://127.0.0.1:8090 python -m pytest e2e -m live
```

A failure uploads `playwright-live-traces` and fails `browser`.

When `secrets.pour` is `true` and the live suite passed, the same container runs Pour. That step has `continue-on-error` and a 35 minute limit:

```bash
E2E_BASE_URL=http://127.0.0.1:8090 python -m pytest e2e -m pour
```

A failure uploads `playwright-pour-traces`. The step failure leaves `browser` successful. The Zeus container is removed at the end of the job.

### Publish job

`publish` runs when `version`, `secrets`, `unit`, and `browser` all succeeded. `secrets` has to succeed even when its `live` output is `false`. A failed `secrets` job leaves the live suite unrun, and that gap does not count as a skipped live check. `browser` succeeds when the stubbed checks passed and any live checks that were required passed. A Pour failure stays on the Pour step and leaves `browser` green.

The job has `contents: write`. It asks `gh release view` for the version tag. An existing release is left as it is, notes included. A missing release is created with `gh release create --title <version> --generate-notes`.

## Same checks against an image on your machine

```bash
docker build -t demo-beer-sample:0.1.3 .
docker run -d --name beer-release-ui -p 8090:8090 \
  -e HOST=0.0.0.0 -e PORT=8090 \
  -e ZEUS_URL=http://127.0.0.1:9 \
  -e ZEUS_USERNAME=tester_beer -e ZEUS_PASSWORD= \
  -e LLM_API_KEY= \
  demo-beer-sample:0.1.3
E2E_BASE_URL=http://127.0.0.1:8090 python -m pytest e2e
docker rm -f beer-release-ui
```

Use the version from `main.py` in the image tag. For a live pass, stop that container, start another with `--network host` and `ZEUS_URL` pointed at a public `:8080` the container can reach, and run `python -m pytest e2e -m live`. Add `LLM_API_KEY` and run `python -m pytest e2e -m pour`.

## Files

| Path | Role |
| --- | --- |
| `requirements-dev.txt` | App requirements, pytest, pytest-playwright |
| `e2e/conftest.py` | Starts the page, or adopts `E2E_BASE_URL` |
| `e2e/catalog.py` | Stub answers for `/api/*` |
| `e2e/trace_stub.js` | Lightning toggle stand-in for the stubbed suite |
| `e2e/test_page.py` | Stubbed browser checks |
| `e2e/test_live.py` | Zeus list checks |
| `e2e/test_pour.py` | Pour and debug-trace checks |
| `e2e/nav.py` | Waits until a list or a Pour finishes |
| `e2e/pytest.ini` | Chromium, markers, failure traces |
| `.github/workflows/ci.yml` | Pull requests and `main` |
| `.github/workflows/release.yml` | Tag, one image build, stubbed and live checks, Pour, GitHub release |
