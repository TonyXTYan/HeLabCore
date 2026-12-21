# Large runs: loading and analysing runs bigger than RAM

Horizon: design, for Tony's review. Added: 2026-12-21. Nothing here is built yet.
Priority and completion: [overview](_readme.md). Companion plan: [run archives](archives.md).
Status words as there: **Proposed**, **Open**, **Inferred**.

## Purpose

Tony (2026-12-21, voice call): some run folders are much larger than RAM, so HeLab has to
load them piece by piece, analysis scripts have to support that, and each analysis should
say whether it works chunk by chunk or needs the whole run in RAM.

## Where HeLab assumes a run fits in RAM today

- **The load builds a whole dataset.** A load reads every shot's TXY in a helper, writes each
  shot's (n, 3) float64 array as an `.npy` artifact (`infra._save_artifact`), and the app
  holds them all in `FolderCache` as one dataset.
- **The view holds every shot.** `DatasetView.shots` is a `Mapping[int, ndarray]` of
  in-memory arrays; `DatasetView.events()` concatenates the chosen shots into one new array.
- **The RAM budget can only refuse.** `helab/utils/large_folder.py` estimates RAM as the TXY
  bytes on disk; above the budget or 10 % of RAM automatic loads don't start, and above 30 %
  of RAM (`REFUSE_RAM_SHARE`) nothing loads. Eviction (`FolderCache`, `RamBudget`) frees whole
  datasets and plots, never parts of one.
- **Scripts get the whole view.** `DatasetAnalysis.compute(context)` reads `context.view`;
  `estimated_bytes` warns from parameters alone, not from the run's size.

**Scale (Inferred).** A TXY line (`t,x,y` as text) is about 30–40 bytes; in RAM an event is
24 bytes (three float64), so RAM ≈ 0.6–0.8 × the TXY bytes. A run of 5 000 shots at 10 MB of
TXY each is about 50 GB of text and 30–40 GB in RAM: beyond a 32 GB laptop before plots.

## Design

### 1 · Shots as a lazy store, not a dict of arrays

**Proposed.** Keep `DatasetView.shots` a `Mapping[int, ndarray]` (no script breaks), but let
its values come from a **shot store** that reads on access and keeps only a bounded set
resident:

- **Backing, in order of preference:**
  1. **Memory-mapped `.npy` per shot** on the local cache or temp disk. The helper already
     writes exactly these artifacts; keeping them in a session spill folder and opening them
     with `np.load(..., mmap_mode="r")` lets the OS page shots in and out. Read-only, zero
     copy, and the RAM budget counts resident pages, not file sizes. Never on a share or
     cloud folder (the cache location rules already refuse those).
  2. **store-v4 TXY segments** (`.hlb`, blosc-zstd chunks of at most 64 MiB): already on
     disk for cached folders, compressed, CRC-checked; a shot costs decompressing its chunk.
  3. **The source** (folder or [archive](archives.md)) as the last resort, read and parsed
     on demand.
- **Not proposed:** Parquet or HDF5. Both add large dependencies (pyarrow, h5py) for what
  `.npy` memory maps and `.hlb` segments already do; revisit only if a columnar query need
  appears.
- **Archives.** An archive is a source like a folder: a first pass streams it in stored
  order into `.npy`/`.hlb`; later random access hits the local copies, never the archive.
  This is why solid 7z and compressed tar are acceptable for big runs: they are read once,
  in order.

### 2 · Chunks: the unit is the shot

The unit of statistical independence in a DLD run is the shot: correlations are counted
within a shot, and shots are the samples for error bars and bootstrap. So:

- **Proposed API** on the view:
  `view.iter_chunks(max_bytes=…, shots=None) -> Iterator[Chunk]`, each `Chunk` holding a
  few whole shots (their ids, events, fingerprints, times), sized to stay under the budget.
- **Within one shot.** A single shot larger than the chunk budget is rare (10⁷ events is
  240 MB, inferred) but possible: the TXY reader streams it in row blocks into its
  `.npy`/segment, and `Chunk` can carry part of a shot with `partial=True`. Analyses that
  need whole shots (pair correlations) declare it and get whole shots, with a refusal above
  the budget naming the shot.
- **Parallel.** Chunks are independent, so a chunked analysis may run on several cores;
  results combine with `merge`.

### 3 · Capability flag on every analysis

**Tony's request.** Each analysis says how it consumes data. **Proposed values:**

| `data_mode` | Meaning | Runs on a run larger than RAM | Examples |
|---|---|---|---|
| `per_shot` | each shot's result depends on that shot only | yes, streamed, in parallel | shot times, counts per shot, per-shot fits, release time per shot |
| `chunked` | reduces over shots with a mergeable state | yes, streamed | histograms, 2D density images, velocity distributions, means and variances, within-shot correlation sums |
| `in_memory` | needs the whole run at once | only if it fits | 3D scatter of every event, global fits over all events, custom scripts |

- **Default for unflagged scripts: `in_memory`** (Tony). Existing and user scripts keep
  working unchanged on runs that fit.
- **Shown in the UI**: a badge in the Scripts panel and the plot's settings ("Streams" /
  "Needs the whole run in RAM").
- **Check before start** (Tony, 2026-12-21; question 1), for an `in_memory` run, from the
  run's estimated RAM. It reuses HeLab's existing limits rather than adding new ones:
  - the RAM budget (Settings › Cache: steps of 1/128 of RAM, default 1/8, at most 1/2);
  - `budget_core.ESTIMATE_WARN_SHARE`: a run's own estimate warns from 50 % of the budget;
  - `large_folder.py`: a load asks above min(budget, 10 % of RAM) and is refused above 30 % of
    physical RAM (`REFUSE_RAM_SHARE`); the estimate is the TXY bytes on disk, about 1.45× the
    RAM they take, so it errs safe.

  The rules (Tony, 2026-12-21; question 1): a **warning** when the estimate reaches 50 % of the
  RAM budget (`ESTIMATE_WARN_SHARE`, as today), with the estimate, the budget and the options
  (fewer shots, a larger budget, a streaming analysis); the run can still start. A **hard
  stop** when the estimate exceeds 75 % of physical RAM: the run can't start (its button
  greyed out, with the reason), because it would swap onto the SSD and wear it. Streaming
  (`per_shot`, `chunked`) runs size their chunks to the budget instead and never hit it.

- **All RAM percentages become settings** in one group (Settings › Memory, Tony: "keep these
  RAM percentages configurable"), each with bounds; a lab pack may preset them:

  | Setting | Default | Bounds (Proposed) |
  |---|---|---|
  | RAM budget | 1/8 of RAM (today's default) | 1 GiB to 1/2 of RAM (today's) |
  | Folder load asks above | 10 % of RAM, or the budget if lower | 1–50 % |
  | Folder load refused above | 30 % of RAM | 10–75 %, and above "asks" |
  | Cache and plots free memory from | 80 % of the budget | 50–95 % |
  | Analysis warns from | 50 % of the budget | 10–100 % |
  | Analysis hard stop above | 75 % of physical RAM | 25–90 % |

  **Fixed floor:** no setting or pack can put a hard stop or a load refusal above 90 % of
  physical RAM (Proposed), so a run is always refused before it would swap. The load refusal
  (30 %) and the analysis stop (75 %) are separate settings: a load holds the dataset beside
  every other plot and tab, while the analysis stop guards one run. **Open:** whether to
  reconcile them into one value.

**Proposed API** for a chunked analysis (beside `compute`, which stays for `in_memory`):

```python
class DatasetAnalysis(HelabAnalysisScript):
    data_mode: ClassVar[str] = "in_memory"            # "per_shot" | "chunked" | "in_memory"

    # chunked and per_shot analyses implement these instead of compute():
    def start(self, context: AnalysisContext) -> State: ...
    def update(self, state: State, chunk: Chunk) -> State: ...     # one or more whole shots
    def merge(self, a: State, b: State) -> State: ...              # associative, for parallel runs
    def finish(self, state: State, context: AnalysisContext) -> AnalysisResult: ...
```

Live fits this naturally: a new shot is one more `update` on the last state, instead of a
full rerun (`added_shots` already says which shots are new; a replaced shot needs its old
contribution taken out, so states keep per-shot parts where replacement matters).

Quick Scripts' function form ([quick scripts](quick-scripts.md) B) can map to `per_shot`
when the function takes one shot, so most quick plots stream for free.

### 4 · What can't be chunked trivially, and how to handle it

- **Pair correlations with cross-shot normalisation** (g⁽²⁾, the momentum Bell analyses):
  the numerator (pairs within a shot) is `per_shot`. The denominator from pairs across
  different shots is not. Options: (a) build it from the product of accumulated
  single-particle densities, which is chunked; (b) pair each shot with its next *k* shots
  only (a sliding window of k+1 shots in RAM), which is local and close to the full
  cross-shot average when shots are exchangeable; (c) two passes, the first storing small
  per-shot histograms. Which one matches the MATLAB references' normalisation will be worked out
  from the lab's MATLAB correlation code before porting (Tony, 2026-12-21: deferred).
- **Bootstrap and error bars**: keep per-shot sufficient statistics (counts, sums, small
  histograms) in RAM, which are tiny, and resample those, never the events.
- **Medians, quantiles, auto-ranges from the data**: two passes, or mergeable sketches
  (fixed-bin histograms, t-digest); the first pass can be the index's saved summary.
- **3D scatter of every event**: draw a uniform sample (reservoir sampling per chunk), and
  say so on the plot ("showing 1 000 000 of 3.2 × 10⁸ events").
- **Global fits over all events**: fit histograms (chunked) instead of events where the
  physics allows; otherwise `in_memory`.

### 5 · Memory budget

One budget, as today (Settings › Cache): resident shot pages, chunk buffers and plot results
count toward it; the shot store evicts resident shots least recently used first, then the
existing eviction applies. A streaming run sizes its chunks to a share of the budget
(**Proposed:** an eighth), so two streaming plots and the GUI fit beside each other.

## Future direction: precomputed intermediates (brainstorm, not planned)

Tony (2026-12-21, voice call): the converter PC could run simple analyses right after
conversion, so other machines fetch results over the network instead of reading every TXY,
and those analyses should stay generic enough for other people's settings, for example
cropping. No current script needs distributed computing, so this is direction only; the
transport belongs to [network runners](network-runners-and-web.md) and result reuse to
[result caching](result-caching.md).

- **Settings-agnostic intermediates.** Precompute fine-binned, uncropped histograms (1D in
  t, x, y and a summed 3D histogram per run, plus per-shot counts and 1D marginals) as
  sufficient statistics. A later crop or rebin is then a slice and a sum, with no TXY read.
  It is exact when crop edges and new bins fall on the fine bin edges; otherwise HeLab falls
  back to the events.
- **Size bound (Inferred).** A 512³ float32 histogram is 512 MB, so 3D stays per run, never
  per shot; per-shot statistics (bootstrap, shot-to-shot noise) use the per-shot 1D parts.
- **Where it stops working.** Pair correlations aren't recoverable from single-particle
  histograms. A fine pair-difference histogram can be precomputed, but a crop on where
  particles sit (a halo selection) changes which pairs count, so those analyses still need
  events.
- **Never in the way.** Run at low priority on the converter PC, behind conversion and Live,
  and key each result by its inputs' hash, the script's version and its settings, as
  results are keyed today.
- **Where the shared results live: an SSD, never the archive drives.** Tony (2026-12-21):
  "the archive drive is a slow spinning disk, so we need it on an SSD." Small random reads
  of many results suit an SSD; a spinning disk pays a seek for each. Results are keyed by
  data root (`.helab-root` UUID plus relative path) and by input hash, script version and
  settings, so they stay valid when a run moves between drives. The likely place is the
  converter PC's local SSD, with other machines pulling from it over the network. It is a
  setting (`results.shared_location`, default HeLab's own cache folder) that a lab pack
  presets; HeLabCore names no machine. **Open:** where exactly; Tony hasn't decided.

## Staged plan (each stage needs Tony's go)

1. Measure on one large run: TXY bytes, RAM after load, time to load from folder, `.npy`
   spill and `.hlb`.
2. The shot store with memory-mapped `.npy` spill; `DatasetView.shots` lazy; `events()` warns
   above the budget. Large folders load instead of being refused, up to the spill disk's room.
3. `data_mode`, the UI badge and the pre-run check; every existing analysis flagged
   (default `in_memory` until ported).
4. `iter_chunks` and the chunked API; port basic plots, density images and velocity
   distributions first, then shot times and release time.
5. Correlations, after checking each normalisation option against the MATLAB references.

## Questions for Tony

1. ~~Refuse or warn above the RAM budget?~~ **Answered (Tony, 2026-12-21):** warn from 50 % of
   the budget, hard stop above 75 % of physical RAM, every percentage a setting under a fixed
   90 % floor. Still open: keep the load refusal (30 %) and the analysis stop (75 %) separate?
2. ~~Which cross-shot normalisation?~~ **Deferred (Tony, 2026-12-21):** it will be worked
   out from the lab's MATLAB correlation code later; not a blocker for this design.
3. Is a local spill of the run's arrays (about 0.6–0.8 × its TXY size, on the cache disk)
   acceptable, or must large runs stream from the source every time?
