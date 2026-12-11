# QC archive reads and expression aggregation

For retained H5AD exports and other random-access operations, the worker validates the existing NPZ and manifest digests, inflates each required NPY member to a private temporary file in 1 MiB buffers and maps it read-only. The archive schema and receipt checksums retain their existing format. Supported NPY 1.0 and 2.0 headers cover the previous NumPy writer and the block writer. Header shape, dtype and payload lengths are checked before decompression. Row order, retained flags and retained count are checked in 8,192-row blocks. Regression coverage regenerates an archive using the previous NumPy writer, verifies all mapped fields and exports it to H5AD.

Expression QC packs six exclusion masks into one byte per cell, reuses the mitochondrial sum buffer for percentages, and accumulates histogram bins in blocks. Exact median calculation partitions a private disk-backed scratch array in place. Tests compare histogram counts, boundaries, extrema and median against the previous NumPy calculation. Existing fixtures also cover overlapping reasons, dense and sparse matrices, zero-library rows and donor alignment.

| Synthetic operation | Previous additional peak RSS | Updated additional peak RSS |
| --- | ---: | ---: |
| Decode nine NPZ arrays for 524,288 cells with 64-character IDs | 158.6 MiB | 12.4 MiB |
| Histogram and exact median of four million values | 68.1 MiB | 33.3 MiB |

Separate processes measured additional high-water RSS around the stated operation. The NPZ probe measures opening arrays before readers traverse them. Touched mapped pages can contribute to RSS. Temporary disk usage grows with the uncompressed arrays, and expression accumulators and export row vectors still scale with cell count.

Public Kang QC retained 24,562 cells and excluded 111. After worker restart, the stored QC exported to ZIP and H5AD. The portable-project integration exported the 12,859-cell mixed cohort again after save, restore and SHA-256 source reconnection. The Python public round trip checked retained row IDs, donor labels, expression values and source integrity. Frontend build and 21 tests, Rust core 23 tests, app compile check and both public Rust integrations passed. Python ran 62 tests with two PBMC-dependent cases skipped.

## Same-source QC history comparison

Comparing two histories from the same H5AD now reads their compressed selections directly. The worker checks both manifest and NPZ digests. It reads cell IDs in chunks of at most 1 MiB and checks row numbers, reason bits and retention masks in groups of 8,192 rows. Every required NPY member still goes through header, payload-length and ZIP checksum validation, including the unused donor IDs and expression metrics. Retained H5AD and cohort exports use read-only mappings for random access.

Legacy NPY 1.0 and 2.0 members can store the same Unicode identifier at different widths or byte orders. The comparison preserves the original row position, embedded nulls, duplicate IDs and zero padding. Regression tests also exercise an ID wider than the read budget, a last-row mismatch and a damaged unused member.

On the public Kang 2018 H5AD, QC runs with minimum detected gene counts of 200 and 400 gave 21,429 cells retained by both, 3,133 retained only at 200, none retained only at 400 and 111 excluded by both. Each transition count matched the previous implementation. In a separate Rust-supervised round trip using minimums of 200 and 300, the restored project compared its histories with the original H5AD disconnected. After SHA-256 relinking, the 24,562-cell historical export matched the original selection and the pre-restore export for expression, cell order, donor labels and feature annotations.

Five fresh worker processes per version were timed on Apple Silicon with the same saved archives and Python environment. Elapsed time includes interpreter startup, checksum verification, comparison and worker exit. Peak RSS is the high-water mark for the whole worker. Scratch writes count only temporary files containing decoded NPZ payloads.

| Paired histories | Median elapsed, before → after | Median peak RSS, before → after | NPZ scratch writes, before → after |
| --- | ---: | ---: | ---: |
| Kang 2018, 24,673 cells | 0.827 → 0.784 s | 56.6 → 52.7 MiB | 6.92 → 0 MiB |
| Synthetic, 262,144 rows | 1.429 → 0.889 s | 193.7 → 61.2 MiB | 207.5 → 0 MiB |

The synthetic selections have 64-character cell-ID fields and 32-character donor-ID fields. They exclude every fifth and seventh row respectively. The wall-time ranges overlap on the smaller real dataset. The larger case showed a reduction across all five runs.

### Repeat the worker measurement

Supply two saved QC history directories from one source. Each contains the report, manifest and NPZ. The probe starts a fresh embedded Python worker per measurement and alternates the order for each repetition. It checks that the returned reports match, including both history identifiers and every transition count.

```sh
git show fb58a66:python/causalmed_worker/selection.py > /tmp/causalmed-selection-before.py
.venv/bin/python python/benchmarks/qc_history_compare.py /path/to/first-run /path/to/second-run \
  --baseline-selection /tmp/causalmed-selection-before.py --repeats 5
```

## Per-cell QC table export

The QC ZIP writer reads the nine NPY members in source-row order and writes directly to `cells.tsv`. Each block has a 1 MiB decoded payload target and a maximum of 1,024 rows to limit the Python objects used for CSV formatting. An individual Unicode field wider than the read budget uses chunked UTF-32 decoding. Trailing padding is discarded, embedded nulls are preserved, and the formatted row still requires memory proportional to its actual text. ZIP64 supports a table that grows beyond the classic ZIP member limit during export.

Both stored and compressed NPZ files retain their original digest and header checks. Each block checks row order and retention against the saved reason bits. A final count check runs before the validated ZIP is published. A regression fixture verifies duplicate and non-ASCII IDs, quoted tabs and newlines, unknown reason bits, missing mitochondrial fractions, and a late error with an existing destination. The Rust supervisor owns the private staging file throughout the operation.

The public Kang integration exports the same QC history before saving the project and again after restoration with the source disconnected. It compares both ZIP members byte for byte and checks every exported row's ID, donor and retained flag against the H5AD and saved selection. The subsequent checksum relink and retained H5AD export exercise the random-access path separately.

Five fresh workers per version exported each saved history on Apple Silicon. The table gives medians for elapsed time and process peak RSS. The compressed ZIP had the same size in both versions, and the SHA-256 of each decompressed member matched on every run.

| Saved history | Elapsed, before → after | Peak RSS, before → after | Temporary decoded NPZ payload, before → after | ZIP size |
| --- | ---: | ---: | ---: | ---: |
| Public Kang 2018, 24,673 cells | 0.571 → 0.395 s | 54.1 → 50.0 MiB | 3.46 → 0 MiB | 335,096 bytes |
| Synthetic load test, 262,144 rows | 1.633 → 0.817 s | 161.1 → 52.0 MiB | 103.75 → 0 MiB | 1,350,794 bytes |

Temporary payload counts the uncompressed array bytes previously written to disk. It excludes the output ZIP. These measurements cover per-cell QC table export from an existing history.

To repeat the measurement on a saved QC history, reuse the previous local `selection.py` from the preceding benchmark. The export probe checks the contents of both ZIP members on every run. It measures the full worker process and verifies the ZIP afterward.

```sh
.venv/bin/python python/benchmarks/qc_history_compare.py /path/to/saved-run \
  --export-table --baseline-selection /tmp/causalmed-selection-before.py --repeats 5
```

## Single-feature donor observations

The first reduction in scalar outcome inspection limited temporary mappings to three columns containing the retained mask, donor IDs and library totals. The worker compares saved cell IDs against the H5AD in source order. It validates row positions, reason bits, retention and missing donors in blocks, and consumes the two unused metrics to verify their archive integrity. Each cohort releases its mappings before the next source opens. The subsequent donor-code measurements below use this three-column implementation as their baseline.

The saved ID reader takes up to 1 MiB of NPY payload at a time and skips trailing UTF-32 padding during chunked decoding of wider slots. Numeric IDs use the source reader’s original conversion blocks because missing values can change the string representation of neighboring integers. Regression cases cover nullable integers, categorical IDs, byte order, invalid row positions and a damaged unused metric with a fresh archive digest.

The public Kang 2018 check uses the saved 24,562-cell selection and the exact feature ID `ISG15`. The Rust integration compares the eight donor observations to a separate full-matrix calculation, saves and restores the project, moves the original and reconnects it by SHA-256. It requires the complete per-source report to match on reinspection.

Each version ran in ten fresh worker processes per history on Apple Silicon, in two batches of five with alternating version order. The compatibility fixture re-encoded the same 24,673 Kang cell IDs in big-endian 1,024-character NumPy slots and regenerated the saved QC digests. Both histories used the original H5AD. The donor counts, means and feature-space digest matched in every run.

| Saved history | Median worker elapsed, before → after | Median worker peak RSS, before → after | Decoded QC columns written to temporary files, before → after |
| --- | ---: | ---: | ---: |
| Original Kang QC history | 1.777 → 1.843 s | 135.9 → 135.1 MiB | 3.46 → 1.34 MiB |
| Same observations with padded cell-ID slots | 1.811 → 2.521 s | 233.0 → 137.9 MiB | 98.33 → 1.34 MiB |

The worker time includes startup, source checksums, feature matching and matrix reads. End-to-end times varied considerably. The padded case took 1.22–3.34 s before and 1.20–3.80 s after, with a higher median after the change. A separate five-pair measurement isolated QC-array preparation, cell-ID comparison and missing-donor counting with the H5AD already open. Median elapsed time for that phase was 0.167 → 0.137 s on the original history and 0.287 → 0.192 s on the padded history.

To compare two source trees, supply the same H5AD and a saved QC history with a complete donor census. Each repetition alternates which worker runs first. The probe checks equality of the complete observation reports.

```sh
.venv/bin/python python/benchmarks/outcome_history_read.py /path/to/kang2018.h5ad \
  /path/to/saved-run ISG15 --baseline-root /path/to/previous-checkout --repeats 5
```

### Compact donor codes

The worker now reads donor names once from the saved NPZ and assigns an integer to each donor with retained cells in the captured census. The supported 30-donor census uses one byte per cell. Vectors over 1 MiB use a private temporary mapping. Names outside the census receive code zero. Retained cells with this code fail the donor-count check, and a cohort with missing retained donors still reports its missing-donor issue. Excluded cells can carry names outside the census. For H5AD dataframe 0.1 reference dictionaries, the worker also compares each archived name with the source label, including on excluded rows.

The archive reader handles both Unicode byte orders and zero-width fields. When a single slot exceeds the read budget, it consumes the entire slot for ZIP integrity and limits decoded text to the length needed for the census or source comparison. Aggregation uses the original 8,192-row blocks and the same within-donor summation order.

On public Kang 2018, the supervised restore and SHA-256 relink test reproduced the entire per-source report for `ISG15` across eight donors and 24,562 retained cells. The public Heart Cell Atlas 20k file exercises the legacy reference dictionary. Both worker versions returned identical `ACTB` observations for all 14 donors and 16,229 retained cells. An independent calculation using the original matrix row sums and source donor column matched all counts and means (relative tolerance `1e-13`), and the source digest matched the saved receipt. A separate regression altered the archived donor name on an excluded row and verified that the worker rejected the mismatched reference.

The table gives medians from five fresh worker processes per version, alternating the launch order. All three histories used the same Kang H5AD. Each compatibility history expanded one ID column to big-endian 1,024-character slots and refreshed the archive digests. Every per-source report matched the original. Temporary disk counts cover uncompressed QC arrays written to private files. Each new run also used a 24,673-byte donor-code vector in memory.

| Kang QC history | Temporary disk, before → after | Peak RSS, before → after | Elapsed, before → after | Process CPU, before → after |
| --- | ---: | ---: | ---: | ---: |
| Original | 1.341 → 0.212 MiB | 132.7 → 131.9 MiB | 8.48 → 10.85 s | 2.48 → 2.85 s |
| Padded donor IDs | 96.591 → 0.212 MiB | 360.6 → 134.7 MiB | 6.09 → 4.59 s | 2.82 → 2.27 s |
| Padded cell IDs | 1.341 → 0.212 MiB | 138.5 → 136.9 MiB | 4.82 → 4.15 s | 2.63 → 2.64 s |

The largest peak-memory reduction occurred with padded donor IDs. The median elapsed time on the original history increased. The five elapsed measurements ranged from 7.06 to 12.87 s before and 4.82 to 13.80 s after. Comparisons use measurements from the same pair of worker versions within each workload.

A six-pair in-process check timed QC preparation and donor-reference verification with the source already open. Median elapsed time on the original history was 0.201 s for both versions. With padded donor IDs it was 0.317 → 0.452 s. The new reader assigns the codes during preparation, and expression aggregation then operates on those codes.

### Streamed library totals

Scalar outcome inspection reads the saved `total_counts` member in the same 8,192-row groups used for the expression matrix. The worker consumes each group in source order, including groups with no retained cells. Normalization uses the saved dtype and the original within-donor summation order.

The retained mask and donor codes each use a 1 MiB memory threshold. Larger vectors use the existing private scratch mapping. This removes decoded full-column files for library totals even when the other vectors spill. QC history ZIP and H5AD export retain their existing readers.

The totals reader drains the member when inspection stops early, so a bad CRC takes precedence over feature lookup or expression issues. Observation metadata is published only after the entire QC archive passes validation. Regression coverage exercises a legacy big-endian integer column, non-finite totals, and a corrupt totals member reached after feature lookup has already abstained.

A 16,391-row synthetic check used an entirely excluded middle group of 8,192 rows and retained cells on both sides. The previous and current workers produced identical reports. The eight retained cells' donor counts and normalized means also matched an independent calculation. The Kang restore test ran with the bundled interpreter and reproduced the original per-source report after moving and reconnecting the H5AD.

Five fresh workers per version inspected each public history on Apple Silicon with alternating launch order. The entire per-source report matched in every comparison.

| Public QC history | Decoded QC scratch, before → after | Peak RSS, before → after | Elapsed, before → after | Process CPU, before → after |
| --- | ---: | ---: | ---: | ---: |
| Kang 2018, `ISG15`, 24,562 retained cells and 8 donors | 222,057 → 0 bytes | 133.9 → 134.5 MiB | 6.10 → 4.65 s | 2.26 → 2.20 s |
| Heart Cell Atlas 20k, `ACTB`, 16,229 retained cells and 14 donors | 180,000 → 0 bytes | 277.9 → 277.0 MiB | 1.26 → 1.20 s | 1.24 → 1.19 s |

Elapsed time, RSS and CPU are medians for the whole worker. The elapsed ranges overlap for both inputs, and the measured peak RSS differs by less than 1 MiB. Scratch counts include only decoded QC arrays written to temporary files.

### Single-feature CSR reads

The scalar outcome worker reads CSR pointers for the active 8,192-row group and projects the requested feature into a vector of retained rows. It skips gaps larger than an index chunk between retained row spans, and coalesces adjacent value chunks that contain matching indices. The entry window is sized for at most 512 KiB of raw index and value payloads. The HDF5 chunk cache and the arrays for matching offsets use additional memory.

The output vector follows source row order. Duplicate coordinates are accumulated in storage order in the original value dtype. The regression test covers an unsorted row, duplicates spanning entry windows, integer overflow, an empty retained row and a long excluded span.

Both comparisons inspect `ACTB` on the 20,000-cell public Heart Cell Atlas file. The 600-gene minimum retained 16,229 cells from 14 donors. The 3,500-gene minimum retained 295 cells from 13 donors. Both versions produced identical per-source reports from each history.

| Retained cells | Decoded matrix payload returned by HDF5, before → after | Largest individual dataset read, before → after |
| --- | ---: | ---: |
| 16,229 of 20,000 | 192.40 → 187.15 MiB | 39.38 MiB → 256 KiB |
| 295 of 20,000 | 192.40 → 6.71 MiB | 39.38 MiB → 140.22 KiB |

The payload probe sums `nbytes` from HDF5 reads of `/X/data`, `/X/indices` and `/X/indptr` during the outcome command. These logical array sizes describe the data returned to Python. Compressed file traffic depends on HDF5 caching and chunk layout.

Five fresh workers per version ran on Apple Silicon with alternating launch order. Times and peak RSS are whole-worker medians.

| Retained cells | Peak RSS, before → after | Elapsed, before → after | Process CPU, before → after |
| --- | ---: | ---: | ---: |
| 16,229 | 290.4 → 172.8 MiB | 3.47 → 3.57 s | 2.89 → 2.95 s |
| 295 | 294.2 → 156.4 MiB | 3.26 → 2.28 s | 2.90 → 1.96 s |

At high retention the elapsed ranges overlap and the median increased by 0.10 s. At low retention all five updated runs were shorter than the fastest baseline run.

```sh
.venv/bin/python python/benchmarks/outcome_history_read.py /path/to/heart.h5ad \
  /path/to/saved-run ACTB --baseline-root /path/to/previous-checkout --repeats 5
```

The bundled-runtime integration test exercised both the Heart Cell Atlas CSR and Kang 2018 CSC paths for `ISG15`. The donor counts and means matched separate full-matrix calculations, and the project's saved outcomes survived restoration and source reconnection.

### Single-feature CSC reads

The backed CSC reader reads just two column pointers and decodes the target column in one pass. It budgets up to 512 KiB of raw index and value payloads per read window. A short column on a large row axis stays sparse, and a stable sort restores row order when needed. Other columns accumulate into a row vector, with private disk storage for vectors larger than the budget. Only retained entries update that vector. The worker then uses the same 8,192-row normalization and donor aggregation groups.

Regression coverage compares tiled, sparse and in-memory reads to the previous SciPy slice on an unsorted column with duplicate coordinates. It checks float32 accumulation across tile boundaries, a retained row without a matching value, an entirely excluded row group, and exactly one read of each index payload entry.

Kang 2018 uses the original CSC H5AD and `ISG15` across 24,562 retained cells and eight donors. For the longer-column case, the benchmark concatenates the real count matrices from STAMP accessions GSM8814960 and GSM8814961 in accession order and writes a separate gzip-compressed CSC H5AD. It inspects `MALAT1`, with 76,535 stored entries, across 52,518 retained cells out of 109,082. The two deposited sample names serve as software test groups. The prepared CSC file and the original Kang file both matched their saved SHA-256 after the runs.

| H5AD and feature | Complete column decodes, before → after | Matrix bytes returned to Python, before → after | Worker peak RSS, before → after | Worker elapsed, before → after | Worker CPU, before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Kang 2018, `ISG15` | 4 → 1 | 536,940 → 118,536 | 133.1 → 133.2 MiB | 7.57 → 6.79 s | 2.05 → 2.04 s |
| STAMP CSC copy, `MALAT1` | 14 → 1 | 8,575,924 → 612,288 | 130.3 → 131.9 MiB | 12.46 → 13.47 s | 2.30 → 2.08 s |

The payload sums decoded `/X/data`, `/X/indices` and `/X/indptr` reads. The updated long column takes two entry windows in one pass. Whole-worker times and peak RSS are medians from five alternating fresh processes per version on Apple Silicon. Elapsed ranges overlap in both cases. The median elapsed time and peak RSS increased on the STAMP copy. Every per-source report matched the previous version, including counts and means.

Eight paired reads with the feature already identified isolated the column projection. Median process CPU time fell from 21.28 to 3.26 ms on Kang and from 72.34 to 6.39 ms on the STAMP copy. Every projected value matched. The bundled-runtime Kang integration also matched a separate full-matrix calculation and reproduced the report after project restore and source relinking.

```sh
.venv/bin/python python/benchmarks/outcome_history_read.py /path/to/kang2018.h5ad \
  /path/to/saved-run ISG15 --baseline-root /path/to/previous-checkout --repeats 5
```

### Retained-only CSC projection

When a full-axis value vector exceeds the 512 KiB memory threshold, the CSC worker estimates the storage for retained values plus a 64-bit-per-row upper bound on the retained index. It uses the compact representation when that estimate fits within half the full-axis value vector. The index uses 32-bit rows when the axis fits and 64-bit rows otherwise. Compact allocations share the 512 KiB threshold and spill to private files together when the estimate exceeds it. A short column can still use the sparse column representation.

The retained index is built in source order. Each decoded tile looks up only retained coordinates using queries of the index's own dtype. This keeps search from widening and copying a mapped index. Values accumulate in source dtype and duplicate storage order. The worker serves the original QC row groups from contiguous retained ranges.

The regression exercises the compact representation in memory and on disk, a short sparse column, and a full-axis in-memory vector. It compares sparse values to the previous SciPy projection and checks that the CSC payload is read once.

The real-data check combines the four prepared STAMP accessions in accession order into a separate CSC H5AD. It has 205,939 original cells and 140,692 stored entries in the `MALAT1` column. The minimum of 350 detected genes retained 15,366 cells (7.46%). The four sample names serve as software test groups. Every complete report matched the previous worker. An independent calculation using the four original H5ADs matched the retained row IDs, library totals, sample counts and means. The benchmark H5AD SHA-256 matched after the runs.

| Measurement on the real H5AD | Before → after |
| --- | ---: |
| Value vector plus retained-row index | 823,756 bytes on disk → 122,928 bytes in memory |
| Decoded matrix bytes returned to Python | 1,125,544 → 1,125,544 bytes |
| Whole-worker peak RSS | 138.3 → 137.9 MiB |
| Whole-worker elapsed | 3.49 → 3.39 s |
| Whole-worker CPU | 2.44 → 2.50 s |

Whole-worker times and RSS are medians from five alternating fresh processes per version on Apple Silicon. Elapsed ranges overlap. The payload counts reads of `data`, `indices` and `indptr`; both versions read the column in three entry windows.

A separate projection-only probe used the real column and then placed its coordinates 64 rows apart on a synthetic 13,180,096-row axis. Both fixtures returned identical retained values byte for byte in every run. The scale fixture keeps the real values and introduces empty rows for storage and memory testing. Each median uses five fresh processes per version. Peak RSS includes the saved retention mask and the worker libraries.

| Projection fixture | Elapsed, before → after | Peak RSS, before → after |
| --- | ---: | ---: |
| Real STAMP CSC column | 24.72 → 9.86 ms | 104.8 → 103.9 MiB |
| Expanded synthetic row axis | 55.43 → 18.07 ms | 157.6 → 115.5 MiB |

On the expanded axis the previous value mapping occupied 50.28 MiB of logical scratch space. The compact implementation used the same 122,928-byte in-memory projection as the real input.

```sh
.venv/bin/python python/benchmarks/outcome_history_read.py /path/to/stamp-csc.h5ad \
  /path/to/saved-run MALAT1 --baseline-root /path/to/previous-checkout --repeats 5
```

### Selective CSC value reads

The worker reads the CSC row indices for each entry window and intersects them with the saved retention mask. A sparse tile yields just the needed value positions. A single consecutive selection uses a slice. Scattered positions use HDF5 point selections in storage order, with up to 4,096 native point descriptors per read. Empty selections require no value read. The worker uses a contiguous slice when retained entries exceed one quarter of a tile or when the coordinate and value buffers would together exceed the size of the slice.

Both the short-column reader and the tiled reader use this selection. Duplicate coordinates retain their original arithmetic order. Regression coverage compares the point, span, dense and empty selections to a contiguous reference on compressed and contiguous HDF5 datasets. The point case spans multiple native batches.

Both histories use the same 205,939-cell CSC H5AD derived from the four real STAMP samples. They inspect the 140,692-entry `MALAT1` column. Minimums of 350 and 450 detected genes retained 15,366 and 434 cells across the four sample groups. Every full report matched the previous worker, and an independent calculation from the original files matched the library totals, retained counts and group means. The benchmark input SHA-256 was verified after the runs.

| Retained cells | Decoded value bytes, before → after | Total decoded matrix bytes, before → after | Whole-worker elapsed, before → after | Peak RSS, before → after | Whole-worker CPU, before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| 15,366 (7.46%) | 562,768 → 61,464 | 1,125,544 → 624,240 | 12.18 → 17.51 s | 132.4 → 133.3 MiB | 3.18 → 3.35 s |
| 434 (0.21%) | 562,768 → 1,736 | 1,125,544 → 564,512 | 7.84 → 9.00 s | 135.0 → 134.9 MiB | 3.00 → 3.00 s |

Times and RSS are medians from five alternating fresh workers per version. The elapsed ranges overlap, with higher updated medians for both histories. A separate eight-pair probe timed the 65,536-entry tile containing 12,614 retained values. Median process CPU increased from 2.02 to 3.60 ms for that tile. The largest decoded value read fell from 256 KiB to 16 KiB and 1,392 bytes respectively.

An instrumented HDF5 file-object driver returned 184,071 bytes in 12 calls for the value dataset in each version and history. The selected positions touched the same compressed chunks in this file. This measures bytes requested from the file object, including chunk metadata. The decoded payload measurements above count arrays transferred to Python.

```sh
.venv/bin/python python/benchmarks/outcome_history_read.py /path/to/stamp-csc.h5ad \
  /path/to/saved-run MALAT1 --baseline-root /path/to/previous-checkout --repeats 5
```
