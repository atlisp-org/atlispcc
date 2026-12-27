# atlispcc — Atlisp Compiler Collection (FAS4 toolchain)

**English** | [简体中文](README.md)

`atlispcc` (**A**uto**L**ISP **C**ompiler **C**ollection) is a command-line compiler
suite that compiles AutoLISP (`.lsp`) to FAS4 bytecode (`.fas`), decompiles FAS4 back
to Lisp, links multiple FAS files, and validates Lisp syntax. Its output follows the
compact-stub layout produced by the AutoCAD compiler and loads and runs inside CAD.

## Features

### Compilation and optimization

- **`.lsp → .fas` compilation** — optional `-O0`…`-O3` optimization, `--analyze`,
  `--report`, source/bytecode `--listing` maps, and reproducible builds via
  `--date` / `--salt`.
- **CAD bytecode compatibility** — emits AutoCAD compact-stub format; supports
  top-level `(progn ...)` wrappers, conditional/nested defuns, multiple kwote
  callbacks (`(function (lambda ...))`), top-level `(set/setq 'sym (lambda ...))`,
  and files with more than 256 symbols (5-byte USUBR / 6-byte FUNC wide forms);
  large @lisp artifacts load and run in CAD.
- **Source and bytecode merging** — `merge` concatenates sources (preserving
  top-level expressions); `link` merges multiple `.fas` files with symbol/function
  renumbering and cross-reference repair, and `--merge-top-level` supports top-level
  control flow (`setq`/`princ`/`if`/`while`/`cond`/`let`).

### Decompilation and format tools

- **`.fas → .lsp` decompilation** — supports self-contained and compact-stub
  layouts; restores all defuns plus seg1 module-code top-level expressions
  (`setq`/`set`/`princ`/`if`/`while`/`progn`/quoted constants); `roundtrip` checks
  that decompiled output validates and recompiles.
- **`.fas ↔ .lasm`** — `disasm` / `asm` are exact inverses; validated round trips
  preserve seg0 byte-for-byte.
- **Artifact overview and analysis** — `info` shows headers, segment sizes,
  symbols and function catalog; `analyze` emits call/dependency graphs in text,
  dot, mermaid or JSON.
- **ZWCAD ZELX** — `zelx` / `unzelx` convert between `.lsp`/`.fas` and `.zelx`.

### Verification and diagnostics

- **Unified check gate** — `check`/`verify` cover `.lsp`/`.fas`/`.zelx`/`.vlx`:
  syntax validation, compile verification, `verify_fas`, VLX structure checks and
  per-member FAS verification; empty modules are valid; wide-format detection
  matches the compiler.
- **Source-positioned static diagnostics** — AST warnings with line/column/end
  ranges: undefined functions, too few/many arguments, possibly unbound variables,
  unused variables, duplicate definitions, dangerous calls/commands; text, JSON
  (`warning_details`/`error_details`) and SARIF 2.1.0 (real `region` positions);
  `--strict` upgrades warnings to failures.
- **Structural diff** — `diff` compares `.fas`/`.zelx`/`.vlx`/`.lsp` for `nsyms`,
  segment sizes, first-diff offsets and symbol/function/member/string set
  differences, with `--json`/`--source`/`--report`.

### Headless execution and validation

- **`run` / `test`** — `.lsp` runs on the SBCL `engine/`; `.fas`/`.zelx`/`.vlx`
  run directly in the built-in **FAS bytecode VM** (`compiler/fas_vm.py`) without
  decompilation; `test` isolates each file and supports directory discovery,
  `--json` and `--stop-on-error`.
- **Built-in runtime** — VM/engine provide `assert*` assertions and common VLISP
  functions (`vl-string-*`, `vl-list->string`, `vl-position`, `vl-every`/`vl-some`,
  `vl-remove-if*`, `wcmatch`, `vl-catch-all-*`, `vl-princ-to-string`,
  `vl-symbol-*`, etc.).
- **FAS behavior diff** — `vm` executes `.fas` directly or compares a fresh source
  build with a target FAS via `--diff SOURCE` (results and captured output).
- **Optimizer semantic validation** — `optdiff` compares `-O0..-O3` execution
  semantics and supports `--fuzz N` random-program differential testing;
  `roundtrip --opt-all` validates all levels and `--eval EXPR` checks source vs
  decompiled VM equivalence.

### Packaging and project builds

- **`bundle` dependency resolution and packaging** — reads `pkg.lsp`/`.lsp`/`.prj`/
  `.prv`, recursively resolves `:REQUIRED`/`:DEPENDS-ON` packages and
  `(require 'ns:*)` libraries, and packs into `.fas` or VRTLIB-1 `.vlx`; supports
  resources (`.dcl`/`.txt` etc.), `--incremental` caching, and downgrades missing
  resources/unresolved libraries to warnings.
- **`bundle --split-dir`** — compiles each source to a separate `.fas`
  (`lib/<ns>/...`, `<package>/...`), copies resources, and writes `manifest.json`
  (modules/load order/resources/compile records).
- **VRTLIB-1 containers** — `build-vlx` / `unpack-vlx` pack/unpack `.fas`/`.dcl`/
  text members in the official layout (`LOAD` record + 4-byte-aligned record table
  + 16-byte footer); `--export` builds the `_VLX` export stub; `--prv` supports
  application specs and load stubs.
- **Batch and incremental builds** — `project` builds every `:FILES` source in
  `pkg.lsp` or Visual LISP `.prj` (skipping resources, JSON reports, `:MERGED`
  linking), with `--incremental`, `--jobs N` and `--watch`.
- **Workspace build** — `atlispcc build --workspace DIR` resolves the
  `packages/*/pkg.lsp` + `lib/src` dependency graph (nodes/edges/topological
  order/cycle detection) with a shared cache keyed by source/options/compiler
  version; supports `--jobs`, `--clean` and `--dry-run`.

### Runtime and extensibility

- **CL-style package system** — compile-time name mangling (`pkg|name`) from
  `defpackage`/`in-package` without changing the FAS4 format.
- **`engine/` SBCL runtime** — AutoLISP evaluation environment independent of
  CAD/FAS (`al-eval-source`/`al-run-file`/`al-repl`) used as a compiler semantics
  cross-checker.

## Installation

```sh
pip install atlispcc
```

This installs the `atlispcc` command (`compiler.cli:main`); module invocation works too:

```sh
atlispcc compile input.lsp output.fas
python -m compiler.cli compile input.lsp output.fas          # equivalent
python -m decompiler.fas4_decompiler input.fas output.lsp    # decompile
python -m tools.validate output.lsp                          # validate
```

> Inside a source checkout you can also use `python -m`: `python -m compiler.cli ...`,
> `python -m decompiler.fas4_decompiler ...`, `python -m tools.validate ...`
> (both `python compiler/cli.py` and `python -m compiler.cli` work; the AST module is
> named `ast_nodes.py` so it no longer shadows the stdlib `ast`).

## CLI quick reference

```sh
atlispcc compile [-O {0,1,2,3}] <input.lsp> [output.fas] [--listing [FILE]]  # compile
atlispcc decompile <input.fas> [output.lsp]                      # FAS → Lisp (incl. top-level forms)
atlispcc disasm <input.fas> [output.lasm]                        # FAS → bytecode listing
atlispcc asm <input.lasm> [output.fas]                           # .lasm → FAS
atlispcc validate <input.lsp>                                    # validate syntax
atlispcc verify|check <paths...> [--json] [--sarif] [--strict]  # source/artifact safety gate (verify alias)
atlispcc run <file.lsp|file.fas...> [--eval EXPR] [--print]      # headless run (.lsp=SBCL engine, .fas=FAS VM)
atlispcc test <files|dirs...> [--json] [--stop-on-error]         # headless tests (assert*, .fas via VM)
atlispcc vm <file.fas|.zelx|.vlx> [--eval EXPR] [--print] [--diff SOURCE] [--json]  # direct FAS bytecode VM / source diff
atlispcc optdiff [source] [--eval EXPR] [--levels 0,1,2,3] [--fuzz N --seed S]      # optimizer semantic diff/fuzz
atlispcc build --workspace <packages-dir> [-o OUT] [--incremental] [--cache-dir DIR] [--jobs N] [--clean]  # workspace graph + build
atlispcc bundle <pkg|pkg.lsp|file.lsp|.prj|.prv> [-o OUT] [--format vlx|fas|both] [--incremental] [--split-dir DIR]  # resolve deps + pack/split
atlispcc diff <a> <b> [--json] [--source]                        # structural diff
atlispcc link [-o OUTPUT] <input.fas> <input.fas> [...] [--merge-top-level]  # link FAS files
atlispcc merge <a.lsp> <b.lsp> [...] -o merged.fas               # merge sources (keeps top-level forms)
atlispcc build-vlx <input...> -o output.vlx [--export ...]       # build a VRTLIB-1 VLX
atlispcc unpack-vlx <input.vlx> [-o DIR] [--list] [--stub FILE]   # unpack / verify
atlispcc zelx <input.lsp|input.fas> [output.zelx]                # build a ZWCAD ZELX
atlispcc unzelx <input.zelx> [output.fas]                        # recover FAS from ZELX
atlispcc info <input.fas|input.zelx|input.vlx> [--json]          # quick overview
atlispcc analyze [-f text|dot|mermaid|json] [-o OUT] [--no-cc] <lsp|fas>
atlispcc roundtrip <input.lsp> [-O {0,1,2,3}] [--pipeline cli|bare] [--opt-all] [--eval EXPR] [--keep]  # round-trip/opt/semantic check
atlispcc project <pkg.lsp|dir|file.prj> [-o OUTDIR] [-O 0..3] [--incremental] [--jobs N] [--watch]  # batch build
```

With no subcommand it defaults to `compile`: `atlispcc <input.lsp> [output.fas]`

### Merge sources (merge)

`link` only merges **defun bodies** from `.fas` files. Top-level expressions
(`setq` / `set` / initialization calls) are interleaved with function
registration in the bytecode and cannot be safely reconstructed. Use the
**source-level** `merge` to keep them:

```sh
atlispcc merge a.lsp b.lsp -o merged.fas
atlispcc merge a.lsp b.lsp -o merged.fas --keep-source merged.lsp   # keep merged source
```

- Inputs are concatenated in command-line order and compiled **once**, so
  top-level expressions run in source order
- `--keep-source` writes the merged `.lsp` for review or reuse
- `.fas` inputs are refused by default (decompiler fidelity for top-level/complex
  forms is still bounded); pass `--allow-lossy-fas` to merge defun bodies only
  (a warning is printed)

### Link FAS files (link)

`link` merges only defun bodies by default; top-level expressions (module code)
are dropped (with a warning). Pass `--merge-top-level` to merge them too:

```sh
atlispcc link a.fas b.fas -o merged.fas --merge-top-level
```

- Supports top-level `setq` / `princ` / calls plus control-flow module code such as
  `if` / `while` / `cond` / `let` (branch relative offsets are relocated), executed in
  input order
- Top-level statements run after all function registration, so they may call any
  merged function
- Output is still one compact stub `.fas`, loadable with `(load "merged.fas")`

> Prefer `merge` when `.lsp` sources are available (source-level merge covers
> every construct).

## Quick start

```sh
# Decompile (tests/cad/i18n-cad.fas is a self-contained CAD sample in the repo)
atlispcc decompile tests/cad/i18n-cad.fas output.lsp

# Validate the syntax
atlispcc validate output.lsp

# Expected: [PASS] output.lsp
```

## Subcommand details

### compile — Lisp → FAS

```sh
# Basic compile
atlispcc compile input.lsp output.fas

# Optimization: 0 = none (default), 1 = basic, 2 = aggressive, 3 = extreme
atlispcc compile -O2 input.lsp output.fas
atlispcc compile -O3 --analyze input.lsp output.fas
```

- `-O1`: constant folding, dead-branch elimination, peephole optimization
- `-O2`: adds constant propagation and dead-assignment elimination, then repeats the
  basic passes
- `-O3`: adds cross-function constant replacement, dead-code elimination and
  small-function inlining

#### Analysis (`--analyze`)

Use `--analyze` with any `-O` level to print compile statistics:

```sh
atlispcc compile --analyze -O3 input.lsp output.fas
```

The report includes function/instruction/constant counts, tail-recursion detection,
per-function parameters/locals/calls, and a before/after comparison when
optimization is enabled.

#### Reproducible builds (`--date` / `--salt`)

The FAS4 trailer key is **salt (6–10 bytes) + the 15-byte `;fas4 crunch` marker**.
The salt follows the Autodesk ANSI-C LCG (`random&`): byte range `1..255` (never
`0x00`), no two adjacent bytes equal, emitted in reverse draw order. The LCG is
seeded from the current time by default, so two builds differ; for byte-identical
output:

```sh
atlispcc compile app.lsp app.fas --date 2/3/26 --salt deterministic
atlispcc compile app.lsp app.fas --date 2/3/26 --salt seed:12345
atlispcc compile app.lsp app.fas --salt hex:0102030405
```

- `--date M/D/YY` pins the trailer stamp `$;A<M>/<D>/<YY>` (default: today)
- `--salt deterministic` uses the fixed salt `01 02 … 08`
- `--salt seed:<n>` generates an Autodesk-shaped salt from that seed
- `--salt hex:<bytes>` sets the salt directly (6–10 bytes; out-of-range salts
  cannot be located by the reader)
- Same source + same `--date`/`--salt` ⇒ **byte-identical `.fas`**
  (locked by `tests/test_fas_trailer.py`)
- `link`, `project`, `asm` and `build-vlx` accept the same two options

#### Compile report (`--report`)

Export statistics and product information as JSON (for CI/tooling):

```sh
atlispcc compile -O2 input.lsp output.fas --report report.json
```

Fields: `source`/`output`/`opt_level`/`encoding`, `analysis` (same as `--analyze`),
an `optimized` snapshot when optimization is on, and `product` (`nsyms`,
`codegen_nsyms`, module registration count, top-level expression count, seg0/seg1
sizes, seg1 item count).

### decompile — FAS → Lisp

```sh
atlispcc decompile input.fas output.lsp
# or via module
python -m decompiler.fas4_decompiler input.fas output.lsp
```

Supports self-contained and compact-stub layouts; restores all defuns plus top-level
expressions in seg1 module code (`setq`/`set`/`princ`/`if`/`while`/`progn`/quoted
constants). Docstrings are not stored in FAS (matching CAD compiler behavior; compare
tools ignore them). Complex top-level/nested defun forms may still have decompiler
semantic edge cases; use `diff`/`roundtrip` to inspect specific outputs.

### validate — syntax check

```sh
atlispcc validate output.lsp
# or via module
python -m tools.validate output.lsp
```

The validator checks parenthesis balance, top-level forms, `C:` commands without
required arguments, symbol legality, and common structural mistakes (too few `if`
arguments, odd `setq` argument count, empty `progn`, …).

Success prints `[PASS] <file>`; failures list each problem.

### roundtrip — round-trip smoke test

One-command self-check per `.lsp`:
`compile → decompile → validate → recompile → compare`.

```sh
atlispcc roundtrip app.lsp          # O0 (default CLI pipeline)
atlispcc roundtrip app.lsp -O2      # with optimization
atlispcc roundtrip app.lsp -O2 --keep   # keep intermediates and print their paths
atlispcc roundtrip app.lsp --pipeline bare  # legacy bare in-memory pipeline
atlispcc roundtrip app.lsp --opt-all     # validate -O0..-O3
atlispcc roundtrip app.lsp --eval "(main 3)" --eval "(get-version)"  # VM semantic check
```

- **Pipeline**: defaults to `cli` (same as `atlispcc compile`) — top-level expressions
  live in seg1 module code and the decompiler restores top-level `setq`/`set`/`princ`/
  `if`/`while` forms. `--pipeline bare` selects the legacy in-memory pipeline.
- The decompiled source is also validated and recompiled (`decompiled → compile: OK/FAIL`).
- The report lists defun/string counts for the original and the decompiled output,
  plus missing/extra items and every string.
- `--opt-all` runs the roundtrip for every optimization level; `--eval EXPR`
  additionally compiles the original and decompiled sources and compares FAS VM
  evaluation results/output.
- Exit code: 0 = PASS, 1 = FAIL (differences, validation failure, recompile failure,
  semantic mismatch, or a compile/decompile exception).

### check / verify — unified source/artifact safety gate

```sh
atlispcc check app.lsp app.fas app.vlx --json
atlispcc verify out.vlx --sarif --report check.json
atlispcc check app.lsp --strict       # warnings become failures
```

- `.lsp`: `tools.validate` + compile + bytecode verification, plus AST warnings with
  line/column/end ranges (`undefined-function`, `too-few/many-arguments`,
  `possibly-unbound-variable`, `unused-variable`, `duplicate-definition`,
  `dangerous-call/command`);
- `.fas`: `verify_fas` (empty modules are valid); `.zelx`: recover to FAS then verify;
  `.vlx`: structure check + every FAS member verified (member results appear in
  `info.members` as well as top-level `errors`/`warnings`);
- wide-format detection matches the compiler (`nsyms > 256` or symbol slots > 256);
- text / JSON (`warning_details`/`error_details` carry source positions or bytecode
  `offset`/`op` plus a diagnostic `code`, e.g. `unk-opcode`, `symbol-out-of-range`,
  `local-index`) / SARIF 2.1.0 (`physicalLocation.region` with real
  `startLine/startColumn/endLine/endColumn`; bytecode issues expose
  `properties.byteOffset`/`opcode`);
- exit codes: `0` pass, `1` fatal verification issue (`--strict` also fails on
  warnings), `2` usage/IO error (missing file, unsupported extension, read failure);
- `verify` is an alias of `check`; the JSON `command` field records the invoked
  subcommand; `--strict` upgrades warnings to failures.

### run / test — headless execution (SBCL engine + FAS VM)

```sh
atlispcc run calc.lsp --eval "(double 21)"
atlispcc run calc.lsp --print
atlispcc test tests/lsp-tests/ --json --report test-report.json
```

Test files can use the built-ins `(assert ...)`, `(assert-true ...)`,
`(assert-nil ...)` and `(assert-equal expected actual [msg])`. `.lsp` tests run in an
isolated SBCL engine process (requires `sbcl`; override with `ATLISP_SBCL` /
`ATLISP_ENGINE`); `.fas`/`.zelx`/`.vlx` tests run directly in the built-in **FAS
bytecode VM** (`compiler/fas_vm.py`) after `verify_fas`, without a decompile
round-trip. `test` directory discovery includes `.lsp` and `.fas`. VM/engine provide
common VLISP built-ins (`vl-string-*`, `vl-list->string`, `vl-position`,
`vl-every`/`vl-some`, `vl-remove-if*`, `wcmatch`, `vl-catch-all-*`,
`vl-princ-to-string`, ...).

### vm — FAS bytecode VM

`compiler/fas_vm.py` executes FAS4 instructions (seg0) and seg1 top-level module
code directly, with no decompilation and no CAD/SBCL dependency:

```sh
atlispcc vm app.fas --eval "(add 2 3)" --eval "(main)"
atlispcc vm app.fas --print
atlispcc vm app.fas --diff app.lsp --eval "(main)" --json
```

- Supports arithmetic/comparisons, `if`/`cond`/`while`/`foreach`/`repeat`/`let`,
  recursion/variadics, lists/dotted pairs/quotes, nested lambda/kwote,
  `apply`/`mapcar`, common VLISP built-ins (`vl-*`, `wcmatch`, `vl-catch-all-*`,
  `assert*`, etc.); CAD-only functions such as `command` are stubs.
- Prints `=> <value>` for `--eval`; `--diff SOURCE` compiles the source to a temporary
  FAS and compares behavior (exit 0 = identical, 1 = differences).
- `.vlx` loads all FAS members in archive order.

### optdiff — optimizer semantic differential / fuzz

```sh
atlispcc optdiff app.lsp --eval "(main)" --levels 0,1,2,3
atlispcc optdiff --fuzz 20 --seed 1 --levels 0,3 --json
```

Compiles at each level, runs the FAS VM with the same `--eval` list, and compares
`last_value`, stdout and per-expression results. `--fuzz N` generates deterministic
random programs; `--report FILE` writes a JSON report.

### build — workspace dependency graph and shared cache

```sh
atlispcc build --workspace ../packages -o build-out --incremental --jobs 4
atlispcc build --workspace ../packages --dry-run --json --report build.json
atlispcc build --workspace ../packages --clean --cache-dir build-out/.cache
```

- Discovers all `pkg.lsp` packages (including a repository-level `packages/`
  directory), parses `:FILES`/`:REQUIRED`/`:DEPENDS-ON`, and resolves
  `(require 'ns:*)` namespaces from `--lib-root` / auto-detected `lib/src`.
- `graph` report contains `nodes` (`pkg:<name>` / `lib:<ns>`), `edges`, topological
  `order`, and `cycles` (cycle errors fail the build).
- Outputs `<outdir>/<package>/<source>.fas` and `<outdir>/lib/<ns>/<source>.fas`.
- `--incremental` uses one shared cache keyed by source hash, options, compiler
  version and source path; `--jobs N` compiles in parallel; `--clean` removes
  outputs/cache; `--dry-run` lists graph/files; `--no-lib` disables lib resolution.

### bundle — dependency resolution and self-contained packaging

```sh
atlispcc bundle packages/at-text -o dist/at-text.vlx
atlispcc bundle packages/at-text --format both -o dist/at-text
atlispcc bundle myapp.lsp --lib-root ../lib/src -o myapp.vlx
```

Resolves `pkg.lsp` `:REQUIRED` / `:DEPENDS-ON` packages (`--search-path`), scans
`(require 'ns:*)` forms and collects `../lib/src/<ns>/*.lsp` (`--lib-root`,
auto-detected), neutralizes resolved `(require ...)` calls, and packs the merged
sources (plus resources) into a `.fas` or VRTLIB-1 `.vlx`. Supports `.prj` / `.prv`
inputs, `--dry-run`, `--keep-source`, `--incremental [--cache-dir]`, `--jobs`,
`--json` / `--report`. Missing resources and unresolved library references are
warnings; the package's own namespace counts as provided.

`--split-dir DIR` disables the merged bundle: each source is compiled to its own
`.fas` (`lib/<ns>/...`, `<package>/...`), resources are copied to `resources/`, and
`manifest.json` records `load_order`, `modules`, `resources` and `compiled` entries.

### diff / listing / incremental builds

- `atlispcc diff a b [--json] [--source]`: structural diff for `.fas`/`.zelx`/`.vlx`/`.lsp`.
- `atlispcc compile --listing FILE`: expression-level source line/column → bytecode
  offset map, top-level positions/module disassembly and disassembly instructions.
- `atlispcc project --incremental --jobs N [--watch]`: cached incremental builds.
- `atlispcc build --workspace DIR`: workspace dependency graph + shared incremental
  build cache (`--jobs`, `--clean`, `--dry-run`).
- `check` adds positioned AST warnings (`warning_details`/`error_details`; SARIF
  `region` line/column ranges).
- Note: `-O3` runs `RemoveDeadFuncs`, which drops unreferenced non-command
  functions; they disappear from the decompiled output by design. Use `-O0`/`-O2`
  when you need a complete per-function round trip.

### info — quick overview

Reads headers and resource sizes without a full decompile:

```sh
atlispcc info tests/cad/t01_math_cad.fas
atlispcc info tests/cad/i18n-cad.fas --json
```

FAS output: layout (`compact` / `selfcontained`), `nsyms`, seg0/seg1 sizes, decrypted
resource size and item count, XOR key length, function catalog, symbol/string counts,
trailer marker. ZELX output: the four `.zelx` parts (X/Y/Z/sub), payload size, key
length and payload entropy.

### analyze — call graph / dependency analysis

Analyzes `.lsp` sources or `.fas` bytecode and emits four formats:

```sh
atlispcc analyze app.lsp                      # text summary
atlispcc analyze app.lsp -f dot  -o app.dot   # Graphviz
atlispcc analyze app.lsp -f mermaid
atlispcc analyze app.fas  -f json             # structured graph data
atlispcc analyze app.lsp --no-cc              # do not treat c:*/*error* as roots
```

The model contains **nodes** (function + in/out degree + root/unused), **edges**
(intra-program call edges), **roots** (`c:*`/`*error*` or functions called from
top-level expressions), **externals** (built-in/external references) and **unused**
(no incoming edges and not a root). For `.fas` input, callee names are recovered from
USUBR/FUNC operands; DEFCODE-registered public functions are promoted to roots to
avoid false "unused" reports.

### disasm — FAS → `.lasm`

Disassembles `.fas` bytecode into readable assembly text (`.lasm`):

```sh
atlispcc disasm input.fas output.lasm
# or
atlispcc disassemble input.fas
```

The output contains a `.format` directive, the symbol table (`.symbols`) and each
function's instruction list (`.function`):

```
.format compact
.nsyms 4

.symbols
  0: SYMBOL hello
  1: SYMBOL x
.end_symbols

.function c:fn0, 0
  0x0000: DEFUN hello, 0
  0x0005: PUSH_G x
  0x000a: INIT_ARGS 2
.end_function
```

### asm — `.lasm` → FAS

Reassembles `.lasm` text into `.fas`:

```sh
atlispcc asm input.lasm output.fas
# or
atlispcc assemble input.lasm
```

`disasm` / `asm` are exact inverses: `.fas → .lasm → .fas` reproduces **seg0
byte-for-byte**. The layout comes from the leading `.format` directive:
`.format compact` (CAD compact stub) loads directly in CAD, `.format selfcontained`
produces the self-contained layout. Assembly syntax is documented in `docs/lasm.md`.

### link — multi-file linking

Merges several `.fas` files into one, renumbering symbols/functions and fixing
cross references:

```sh
atlispcc link lib1.fas lib2.fas main.fas -o combined.fas
```

At least two inputs are required; the default output name is based on the last input.

The linked output is **byte-for-byte identical** to compiling the same sources with
the CAD compiler (seg0 + seg1 + nsyms + items; `tests/cad/link/*_cad.fas` golden
regression). Real CAD can load it and call every function:
simple multi-function files (`add`/`mul`), cross-file references
(`square`/`sum-squares`), multi-file multi-argument cases (`f1`/`f2`/`f3`), and
duplicate names where the first definition wins.

```sh
atlispcc link lib.fas program.fas -o combined.fas
# In CAD: (load "combined.fas") then call every function from lib/program
```

### build-vlx — build a VRTLIB-1 VLX container

Packs `.fas` / `.dcl` / text members into the official **VRTLIB-1** container:

```sh
atlispcc build-vlx app.fas -o app.vlx
atlispcc build-vlx app.fas res/dlg.dcl readme.txt -o app.vlx --export main setup
atlispcc build-vlx app.fas -o app.vlx --no-separate-namespace --no-protected
atlispcc build-vlx --prv app.prv              # pack from a VLIDE .prv spec
atlispcc build-vlx --prv app.prv --json       # packing report (members/switches/errors)
atlispcc unpack-vlx app.vlx -o dist/app       # unpack (structural check by default)
atlispcc unpack-vlx app.vlx --stub load.lsp   # emit (load "…") loader stub
atlispcc info app.vlx                         # show the LOAD spec and member table
```

Container layout (byte-for-byte identical to AutoCAD `PRV`/`KLB` output):

```
"VRTLIB-1" + u32 footer offset
record #0  u32 total, u16 tag=1240, u8 len, "LOAD", LOAD spec text
record #n  u32 total, u16 tag,    u8 len, NAME,  payload   (each 4-byte aligned)
u32 0 + "VRTLIB-1" + u32 0                                (16-byte footer)
```

- Record tags: `1330` = `.fas`, `1350` = `.dcl`, `1335` = text, `1340` = `.dvb`
- Member names are the uppercased `basename` (DBCS double-byte pairs preserved);
  payloads are byte-identical to the standalone files
- LOAD spec: `((:protected . T) (:active-x . T) (:separate-namespace . T) (:load-file-list (:fas "app.fas") …))`
- `--export` compiles an extra `_VLX` export stub (`(vl-doc-export 'main)`) and
  appends it to the LOAD list
- Text/`.dvb` members are carried as resources only, never listed in the LOAD spec
- `--prv <file>` reads a Visual LISP application spec: `:lsp` members are compiled,
  `:prj` projects are built first, `:require-file-list` becomes resources; `:target`
  selects the default output (`-o` wins)
- `--date` / `--salt` also apply to packing (forwarded to the internal compile/link)
- `--prv --json` / `--report <path>`: structured packing report (`target` / `members` /
  `compiled` / `switches` / `errors` / `diagnostics`); exit code 1 means errors

### project — package/project batch build (CI / agents)

Reads `:FILES` from `pkg.lsp`, or `:OWN-LIST` from a Visual LISP `.prj`, compiles
every Lisp source and skips resources (`.pat` / `.dwg` / `.txt` …):

```sh
atlispcc project packages/at-landscape
atlispcc project packages/at-landscape -o dist/at-landscape -O2
atlispcc project packages/at-landscape --json --report build-report.json
atlispcc project packages/at-landscape --dry-run     # list files only
atlispcc project myapp.prj                           # Visual LISP project
```

`.prj` support:

```lisp
(VLISP-PROJECT-LIST
  :NAME "demo"
  :OWN-LIST ("src/a.lsp" "src/b" "src")     ; dirs are scanned recursively; .lsp is appended
  :PROJECT-KEYS (:BUILD (:OPTIMIZE :LINK) :SAFE-MODE T :MERGED T :MSGLEVEL 1)
  :FAS-DIRECTORY "./build")                  ; -o wins
```

- `:MERGED T` with ≥2 modules links them into `<NAME>.fas` (renamed to
  `<NAME>_merged.fas` if it would collide with a module)
- `:BUILD (:OPTIMIZE …)` without an explicit `-O` compiles with `-O1`
- `:REQUIRE` / `:LOAD` dependencies are appended after `:OWN-LIST`
- A single failure does not abort the batch (`--stop-on-error` changes that)
- Exit code: 0 when everything succeeds, 1 on compile errors or missing files
- `--json` prints `summary` (ok/error/missing/skipped) plus per-file
  `status/bytes/elapsed_ms/log`

### zelx — build a ZWCAD ZELX

Builds a ZWCAD `.zelx` distribution directly from `.lsp` or `.fas` (no LispConverter GUI):

```sh
atlispcc zelx app.lsp app.zelx      # .lsp is compiled to FAS4 first
atlispcc zelx app.fas app.zelx      # convert an existing .fas
```

- `.zelx` = `!ZAS` container: payload (resources) + segment-1 directory (function
  bytecode) + rolling XOR encryption
- The algorithm follows ZWCAD's format conversion rules; small/simple
  files are **byte-for-byte identical** to the official output (15/15 samples)
- Complex files (many symbols/top-level expressions) still need ZWCAD's compressed
  re-encoding (module-code re-encoding + symbol reordering); see `docs/zelx-format.md`

## Complete workflow

```sh
# 1. Compile Lisp → FAS (with optimization)
atlispcc compile -O2 source.lsp program.fas

# 2. Link several FAS files
atlispcc link lib.fas program.fas -o combined.fas

# 3. Decompile and validate
atlispcc decompile combined.fas combined.lsp
atlispcc validate combined.lsp
```

## Testing in CAD

**Automated live verification** (recommended):

```sh
make cad-test    # or: python scripts/cad_verify.py
```

`scripts/cad_verify.py` compiles t01–t24 + i18n, loads them in CAD and asserts the
return values (25 checks).

> **Auto-closing CAD modal dialogs**: CAD occasionally shows a modal dialog (an
> `alert` error box, a command-abort box) that blocks `atlisp-mcp` eval calls.
> `tools.cad_dialog_killer` closes them automatically:
>
> ```sh
> python -m tools.cad_dialog_killer <cad-pid> --watch --timeout-s 3600 &
> python -m tools.cad_dialog_killer all --watch --timeout-s 3600   # all CAD processes
> python -m tools.cad_dialog_killer <cad-pid>                      # one-shot scan
> ```
>
> The tool is C# (`tools/src/cad_dialog_killer.cs`) compiled to an exe on first run;
> it enumerates CAD windows, detects visible `#32770` dialogs and clicks their
> buttons. Verified to unblock MCP sessions (2026-08-08). Requires Windows + .NET
> Framework.

Manual testing:

```lisp
;; Load a compiled FAS file
(load "D:/atlisp-test/add.fas")
(add 2 3)  ;; → 5

;; Batch test
(load "D:/atlisp-test/test_all_final.lsp")
```

### Verified CAD compatibility (AutoCAD 24.1s)

| Feature | Status | Example |
|---------|--------|---------|
| Simple functions | ✅ | `(add 2 3)` → 5 |
| Recursion | ✅ | `(fact 5)` → 120 |
| if/while/cond | ✅ | `(sum-to 5)` → 15 |
| Local variables | ✅ | `(swap 1 2)` → (2 1) |
| String concatenation | ✅ | `(greet "CAD")` → "Hello, CAD!" |
| Cross-function references | ✅ | `(sum-sq 3 4)` → 25 |
| Tail recursion | ✅ | `(sum-tail 5 0)` → 15 |
| &optional/&rest | ✅ | `(f 3 2)` → 5, `(g 1 2 3)` → (1 (2 3)) |
| Pythagoras | ✅ | `(hypot 3 4)` → 5.0 |
| Top-level setq/set | ✅ | setq runs correctly before and after defuns |
| lambda/quote | ✅ | `(map-inc '(1 2 3))` → (2 3 4); lambda params localized |
| vla-/vlax- ActiveX | ✅ | `(t22-acad-doc)` returns the document object; output byte-identical to the CAD golden |
| `command` interaction | ✅ | `(t23-created-circle-p)` → T (draw → assert → clean up) |
| `*error*` handling | ✅ | `(t24-handler-test)` → "handler-ran" (live t24_star_error case) |
| **Multi-file linking** | ✅ | `atlispcc link` output is byte-identical to a direct CAD build; every function is callable in CAD (cross-file refs, multiple args, name collisions) |
| **VLX (VRTLIB-1)** | ✅ | `atlispcc build-vlx` output loads with `(load "app.vlx")`; `--export` functions are visible in the host namespace (`(SUBR 42)`), unexported ones stay isolated |

> A single-function file (`fun.lsp`) is byte-for-byte identical to the decrypted CAD
> compiler output.
> `CAD_T_SERIES_IDENTICAL` locks **6 byte-identity** cases (andor/and2/or2/andval +
> chinese + qsingle; the original t0X sources moved to `tests/compile_src/` and are
> covered by structural assertions); the split i18n modules are in the same regression.
> Link output matches the **3 CAD goldens** under `tests/cad/link/*_cad.fas`
> byte-for-byte.
> Live CAD verification: **25/25** (`scripts/cad_verify.py`, t01–t24 + i18n).
> **VLX live verification** (2026-11, AutoCAD 24.1s): `python scripts/cad_verify_vlx.py`
> builds a probe VLX, loads it, and asserts `(type vlx-probe)` = SUBR, the call returns
> 42, and the unexported function stays nil (separate-namespace isolation works).
>
> **@lisp kernel full comparison** (2026-08-27): all **67 `.lsp` files** under
> `../kernel/src/` are **byte-for-byte identical** to AutoCAD 24.1s output
> (`(vlisp-compile 'st ...)`) in seg0 + seg1 + nsyms, including conditional defun
> binding, native LET, vlax-for enumeration, nested defuns and `&optional`/`&rest`
> variadics. Status is re-checked with `scripts/kernel_compare_http.py` (ours→compare).
>
> **@lisp package atlisp_u full comparison** (2026-08-29): `tests/atlisp_u.lsp`
> (502 functions + 221 top-level forms) is **byte-for-byte identical** to the CAD
> golden `tests/atlisp_u_cad2.fas` in seg0+seg1+nsyms, covering commands+top-level
> gvar slot remapping, top-level kwote lambda func-obj slots, conditional defun mid
> emission and `set` protocol slots.

## Complete example

```sh
# compile → decompile → validate
atlispcc compile input.lsp input.fas
atlispcc decompile input.fas recovered.lsp
atlispcc validate recovered.lsp

# Decompile an in-repo CAD sample
atlispcc decompile tests/cad/i18n-cad.fas output.lsp
atlispcc validate output.lsp
```

## Package system (CL-style namespace)

### Syntax

```lisp
(defpackage vec
  (:use)
  (:export vec2 vec3))

(in-package vec)

(defun vec2 (x) (+ x 1))   ; internally mangled to vec|vec2

;; cross-package call:
(in-package app)
(defun foo (x) (vec:vec2 x))  ; resolved to vec|vec2 at compile time
```

### How it works

- CL-style packages operate at **compile time** and do not affect the FAS4 format
- Package-qualified function names are encoded as flat symbol names (`pkg|name`)
- The FAS4 binary format is unchanged, so every CAD can load the output
- The decompiler restores `pkg|name` → `pkg:name`
- Only `defun` names and `pkg:name` references are affected; locals are untouched

## Optimization levels

| Level | Description |
|-------|-------------|
| `-O0` | No optimization |
| `-O1` | Basic cleanup: `(+ 1 2)` → `3`, `(if T e1 e2)` → `e1`, `(progn x)` → `x` |
| `-O2` | Aggressive: `(setq x 3) (+ x 1)` → `(+ 3 1)`, removes unused `setq` |
| `-O3` | Extreme: inlines single-call functions, cross-function constant replacement, removes dead code after `exit`/`quit` |

## Helper tools

Analysis helpers in `tools/` (shipped with the pip package, runnable with `python -m`):

- `tools.fas-analyzer` — FAS4 file analysis (`--dump`/`--json`)
- `tools.fas-split` — function splitting (`--trim`/`--outdir`)
- `tools.decrypt_fas4` / `tools.crack_key` — decryption / key recovery
- `tools.find_key` — locate the XOR key inside a FAS
- `tools.validate` — syntax / dangerous function (`quit`/`exit`/`startapp`) / dangerous
  command (`command-s` invoking shell/del …) / unused-local checks for generated `.lsp`
- `tools.compare_lsp` — `.lsp` diff analysis
- `tools.zelx_info` / `tools.zelx_diff` / `tools.zelx_build` / `tools.zelx_to_fas` —
  ZWCAD `.zelx` inspect/diff/build/recover (format conversion)
- `tools.lisp_converter_auto` — ZWCAD LispConverter.exe GUI automation (sample generation)
- `tools.cad_probe` — MCP CAD interaction helper (development/debugging)
- `tools.cad_dialog_killer` — auto-close CAD modal dialogs (alert etc.) that block MCP
  sessions; `python -m tools.cad_dialog_killer <pid> [--watch]`
- `scripts/cad_verify.py` / `scripts/cad_verify_vlx.py` — live CAD verification
  (compiled-output assertions / VRTLIB-1 VLX loading with namespace exports; use
  `--remote-file probe.vlx --wait 5` when the shared directory has not refreshed)
- `scripts/package_matrix.py` — full @lisp packages bundle/compile compatibility
  matrix (`--dry-run` / `--bundle` / `--check` / `--json --report`)
- `scripts/packages_compare.py` — @lisp packages CAD golden byte comparison
  (`seg0+seg1+nsyms`; missing goldens are reported as `missing_golden`)
- `scripts/benchmark.py` — performance benchmark (compile/decompile/link, `--json` / `--baseline`)
- `tools.analyze_rosetta` — Rosetta code analysis

Usage and output are documented in `docs/development.md`.

## Compatibility

The decompiler adds wrapper helpers to avoid built-in name collisions:

- `fas-polar1` / `fas-rtos1` / `fas-rtos3`
- `fas-getvar2` / `fas-getvar3`
- `fas-1-`
- `in_param` / `fas-assoc-value`
- `fas-select-entity` / `projet_pa_projet_ar_projet`

Different CAD platforms may be unable to load another platform's `.fas` files, so
this project emits plain `.lsp` text.

## Limitations

- `bundle` packages `pkg.lsp` dependencies, `(require 'ns:*)` library namespaces and
  resource files automatically, but does not resolve non-Lisp binary dependencies
  such as `.arx` / `.odcl`
- `bundle` missing resources / unresolved library references are warnings (skipped /
  `require` kept); `.arx` / `.odcl` are not resolved
- `run`/`test` execute `.fas`/`.zelx`/`.vlx` in the built-in FAS VM; CAD-only
  ActiveX/DCL/OS interactions are out of VM/engine scope (`command` etc. are stubs)
- Some behavior is inferred from bytecode rather than recovered from original source;
  `tests/atlisp_u.lsp` roundtrip now passes validate/recompile/missing checks, though
  decompiled output can contain extra `-lambda-` helper defuns
- Output may require manual cleanup

## Development

The repository ships Makefile shortcuts (`make help` lists them all):

```sh
make test        # full pytest suite
make check       # py_compile + pytest + disasm→asm round trip + byte-identity
make lint        # black --check + mypy
make format      # black formatting
make build       # build distributions
make clean       # remove build artifacts and caches
```

## Documentation

- `docs/cad-stub-format.md` — AutoCAD compact-stub format and compatibility notes (core)
- `docs/fas-format.md` — FAS4 binary format reference
- `docs/opcodes.md` — opcode reference
- `docs/vlx-format.md` — VLX (VRTLIB-1) container format, LOAD spec and validation
- `docs/lasm.md` — LASM assembly reference (disasm/asm text format)
- `docs/compilation-process.md` — how `.lsp` becomes `.fas`, stage by stage
- `docs/development.md` — architecture, pipeline, tests, coding conventions
- `docs/development-plan.md` — plan, known issues and roadmap
- `engine/` — SBCL AutoLISP runtime (`engine/atlisp.asd`), experimental cross-checker

## Security

Review decompiled `.lsp` output before use, and test it in an empty drawing first:
some commands can create, modify or delete drawing entities.
