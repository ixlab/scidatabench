<h1>
  SciDataBench
  <a href="https://www.neonscience.org"><img align="right" height="32" hspace="8" src="assets/logos/nsf-neon.png" alt="NSF NEON, operated by Battelle"></a>
  <a href="https://www.osu.edu"><picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logos/osu-white.png">
    <img align="right" height="40" hspace="8" src="assets/logos/osu.png" alt="The Ohio State University">
  </picture></a>
  <a href="https://imageomics.org"><img align="right" height="36" hspace="8" src="assets/logos/imageomics.png" alt="Imageomics Institute"></a>
</h1>

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.23748379.svg)](https://doi.org/10.5281/zenodo.23748379)


![SciDataBench overview: each scenario comes from a published paper whose reported result is the answer key, and walks an agent through four phases (find identifiers, retrieve the data, preprocess, get the answer). One scenario set: 429 scenarios on 15 platforms, all with phases 1 and 2 and 284 also with phases 3 and 4.](assets/overview.png)

Can a language agent get the right data out of a real scientific data API?

SciDataBench gives an agent a researcher's request and checks the answer
against a published paper that used the same API. Every scenario walks through
the same four phases:

1. **Find the identifiers** the request needs (a site code, a taxon key, a
   parameter code, …).
2. **Write the API calls** that retrieve the data.
3. **Process the data** into an intermediate number.
4. **Answer the research question** with the paper's headline number.

Every scenario comes from a different published source, **429** in all
(428 papers and one report), listed in [PAPERS.md](PAPERS.md). The scenarios
cover fifteen platforms:

| Platforms | Scenarios | With phases 3 and 4 |
|---|---:|---:|
| National Ecological Observatory Network (NEON), Global Biodiversity Information Facility (GBIF), U.S. Geological Survey (USGS) Water Data, U.S. Environmental Protection Agency Air Quality System (EPA AQS) | 245 | 245 |
| Argo, American Community Survey (ACS), Ensembl, iNaturalist, Materials Project, National Oceanic and Atmospheric Administration Global Historical Climatology Network (NOAA GHCN), Ocean Biodiversity Information System (OBIS), PANGAEA, USGS Earthquake Catalog, VizieR | 181 | 36 |
| NatureServe Explorer | 3 | 3 |
| **Total** | **429** | **284** |

Every scenario has phases 1 and 2. Phases 3 and 4 are included where the
source's reported result could be reproduced from the data the gold API calls
return. The ten platforms of the second row are the ones the paper uses to
study onboarding onto an unfamiliar platform.

The scenario files and their fields are described in the
[dataset card](data/README.md).

The paper's supplementary material (grading specifications, threshold
sensitivity, pricing and per-model results) is in
[`supplementary/`](supplementary/README.md).

## Install

Python 3.12:

```bash
git clone https://github.com/ixlab/scidatabench.git
cd scidatabench
pip install -r requirements.txt
```

Set an API key for the model you want to test:

```bash
export GOOGLE_API_KEY=...        # Gemini models
```

Any model behind an OpenAI-compatible endpoint (for example a local vLLM
server) works too — see [Other models](#other-models).

## Quick start

Run one scenario through phases 1 and 2:

```bash
python scripts/run_eval.py \
    --model gemini-3-flash-preview \
    --run-id quickstart \
    --scenario usgs/usgs_030 \
    --phases 1,2 --no-sandbox
```

The agent's answer and full trace for each phase land in

```
results/runs/quickstart/per_scenario/usgs/usgs_030/
    phase_1.json    # "binary_pass": true or false
    phase_2.json    # the API calls the agent wrote
```

Phase 2 is graded on the data the calls actually return, so it takes two more
commands — see [Grading phase 2](#grading-phase-2).

## Running the full benchmark

Phases 3 and 4 work on data that has already been downloaded, so they need the
**gold snapshot**[^gold] first (see [Gold snapshots](#gold-snapshots)). Then:

[^gold]: *Gold* (also called ground truth) refers to the reference output for a
    phase, against which an agent's output is graded. The *gold snapshot* is the
    data returned by each scenario's gold (reference) API calls: phases 3 and 4
    work on it, and phase 2 is graded against it.

```bash
python scripts/run_eval.py --model gemini-3-flash-preview --run-id my_run
```

Useful options:

| Option | What it does |
|---|---|
| `--platform usgs,gbif` | only these platforms |
| `--scenario <platform>/<name>` | only this scenario (repeatable) |
| `--phases 1,2` | only these phases |
| `--workers 8` | run scenarios in parallel |
| `--limit 5` | stop after 5 scenarios |
| `--no-resume` | redo phases that already have a result |

Runs resume by default: rerunning the same `--run-id` skips finished phases.
A scenario without phases 3 and 4 runs only phases 1 and 2.

## Grading phase 2

Execute the calls the agent wrote, then compare what they returned with the
gold snapshot:

```bash
python scripts/execute_calls.py --run-id my_run
python scripts/grade_phase2.py  --run-id my_run
```

`grade_phase2.py` prints a pass rate per platform and writes a
`phase_2.exec.json` next to each `phase_2.json`.

Executing the calls needs the platforms' credentials:

| Variable | Platform |
|---|---|
| `NEON_TOKEN` | NEON |
| `API_USGS_PAT` | USGS Water Data |
| `AQS_USER`, `AQS_KEY` | EPA AQS |
| `CENSUS_API_KEY` | American Community Survey |
| `MP_API_KEY` | Materials Project |

NatureServe Explorer needs no key.

## Reading the results

Every phase writes one JSON file; `binary_pass` says whether it passed. A quick
pass rate per phase:

```python
import json, glob, collections
passed, total = collections.Counter(), collections.Counter()
for f in glob.glob("results/runs/my_run/per_scenario/*/*/phase_[134].json") + \
         glob.glob("results/runs/my_run/per_scenario/*/*/phase_2.exec.json"):
    phase = f.split("phase_")[1][0]
    total[phase] += 1
    passed[phase] += json.load(open(f)).get("binary_pass") is True
for phase in sorted(total):
    print(f"phase {phase}: {passed[phase]}/{total[phase]}")
```

## Gold snapshots

Phases 3 and 4 read the data the gold API calls return, and phase 2 is
graded against it. Download it from the live APIs:

```bash
python scripts/build_gold.py --bench-root data/scidatabench --out gold/scidatabench
```

The platforms keep adding records, so data downloaded today can hold more
than ours did. `snapshots/` records the snapshot we used: for every gold call,
when we downloaded it (`downloaded_at`) and how many rows it returned
(`rows`). To work on the same data as the paper, drop the records dated after
each call's `downloaded_at`, then compare row counts to find calls that still
differ — some platforms, such as USGS and EPA AQS, also revise values in
place.

## Other models

Point the harness at any OpenAI-compatible endpoint:

```bash
python scripts/run_eval.py --model Qwen/Qwen3.6-27B --provider openai \
    --base-url http://localhost:8000/v1 --run-id qwen_run
```

Use `--api-key-env MY_KEY_VAR` if the endpoint needs a key.

## Giving the agent a platform guide

`skills/` holds short guides to the platforms of the paper's onboarding
experiment, written by an onboarding agent. They also cover CMIP6, which has
since been dropped from the dataset. Pass one to the task agent with
`--skill`:

```bash
python scripts/run_eval.py --model gemini-3-flash-preview --run-id with_guide \
    --platform argo,census_acs,ensembl,inaturalist,matproj,noaa_ghcn,obis,pangaea,usgs_eq,vizier \
    --phases 1,2 --skill skills/gemini-3.7-flash/exec
```

To write your own guides with an onboarding agent:

```bash
python scripts/run_onboarding.py --condition exec \
    --model gemini-3.7-flash --out-dir skills/my-guides/exec
```

`--condition search` lets the onboarding agent read documentation on the web
instead of calling the platform's client (set `TAVILY_API_KEY` or
`SERPER_API_KEY` for search).

## Rephrased requests

`data/perturbations/` holds rewritten versions of the NEON, GBIF, USGS Water
Data and EPA AQS requests (same task, different wording), to check whether an
agent's result depends on the exact phrasing:

```bash
python scripts/run_eval.py --model gemini-3-flash-preview --run-id reworded \
    --bench-root data/perturbations/phase1-catalogue-synonym --phases 1
```

## Sandbox

By default `run_eval.py` runs inside a
[bubblewrap](https://github.com/containers/bubblewrap) sandbox, and the
agent's `run_python` and `run_bash` run in a separate process with its own,
narrower view: the Python environment, the current scenario's gold data
(phases 3 and 4, read-only) and a directory for the phase's output files.
Scenario files, other scenarios' data, earlier records and the harness source
are not there, whatever the agent runs, and the model's API keys are not in
its environment. It needs `bwrap` installed and an existing, unused directory
as the parent of `SCIDATABENCH_SEALED_ROOT` (default
`/srv/scidatabench-sealed`). Use `--no-sandbox` to skip it, for example when
trying things out; the agent's process then has no such isolation.

## What's in the repository

```
data/          the scenarios (one JSON file each), lists of their source
               papers, and the dataset card
PAPERS.md      the 429 sources, with DOIs
skills/        platform guides for the onboarding experiment
harness/       the task agent: prompts, tools, runner
grading/       graders for all four phases
executor/      runs API calls for phase 2 and for the gold snapshot
scripts/       the commands above
snapshots/     when each gold call was downloaded, and its row count
supplementary/ supplementary material for the paper
```

## Citation

If you use SciDataBench, please cite the repository, as below, and cite the
source papers of any scenarios you report on individually (see
[PAPERS.md](PAPERS.md)) and attribute any platform data you use as
described in the [dataset card](data/README.md#licensing-information).

```bibtex
@software{scidatabench,
  author    = {Yoo, Hojin and Sokol, Eric and Laney, Christine and
               Alhazmi, Hamoud and Berger-Wolf, Tanya and Nandi, Arnab},
  title     = {SciDataBench: A Paper-Grounded Benchmark for Language
               Agents on Scientific Data APIs},
  year      = {2026},
  publisher = {Zenodo},
  doi       = {10.5281/zenodo.23748379},
  url       = {https://github.com/ixlab/scidatabench}
}
```

## License

- **Code** (`harness/`, `grading/`, `executor/`, `scripts/`): [MIT](LICENSE).
- **Benchmark data** (`data/`, `snapshots/`), **platform guides**
  (`skills/`) **and supplementary material** (`supplementary/`):
  [CC BY 4.0](data/LICENSE). You are free to use, share and adapt them;
  please cite SciDataBench when you do.
- **Data you download** with `build_gold.py` or by running the benchmark
  remains under each data platform's own terms. See the
  [dataset card](data/README.md#licensing-information) for how to attribute
  it.

## Funding and acknowledgements

This work was supported by the [Imageomics Institute](https://imageomics.org/),
which is funded by the US National Science Foundation's Harnessing the Data
Revolution (HDR) program under
[Award #2118240](https://www.nsf.gov/awardsearch/show-award?AWD_ID=2118240)
(Imageomics: A New Frontier of Biological Information Powered by
Knowledge-Guided Machine Learning), and by the
[FAIR4AI-Bio](https://github.com/FAIR4AI-Bio) initiative, funded by the NSF
Findable Accessible Interoperable Reusable Open Science (FAIROS) program under
[Award #2531922](https://www.nsf.gov/awardsearch/show-award?AWD_ID=2531922)
(Collaborative Research: Disciplinary Improvements: AI-ready Ecology and
Biodiversity Data Infrastructure for Open Science).

This material is based in part upon work supported by the
[National Ecological Observatory Network (NEON)](https://www.neonscience.org),
a program sponsored by the U.S. National Science Foundation (NSF) and operated
under cooperative agreement by Battelle.

Any opinions, findings and conclusions or recommendations expressed in this
material are those of the author(s) and do not necessarily reflect the views
of the National Science Foundation.