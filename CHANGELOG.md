# Changelog

本文件记录 atlispcc 的版本变更。格式参考 [Keep a Changelog](https://keepachangelog.com/)，
版本号遵循 [SemVer](https://semver.org/)。

## [0.3.1] — 2026-12-19

### Added

- **无 CAD 执行与测试**：`atlispcc run` / `test` 支持 `.lsp`（`engine/` SBCL）与
  `.fas`/`.zelx`/`.vlx`（内置 FAS 字节码 VM，`verify_fas` 校验后直接执行）；
  `test` 逐文件隔离运行并自动发现目录内 `.lsp` + `.fas`，支持 `--json`/
  `--stop-on-error`；无效 FAS 清晰失败。
- **`atlispcc diff`**：结构化对比两个 `.fas` / `.zelx` / `.vlx` / `.lsp`
  文件（nsyms、seg0/seg1 大小与首个差异偏移、符号/函数差集、VLX 成员/LOAD
  规格、源码 defun/字符串差集），支持 `--json`、`--source`、`--report`。
- **增量构建与 watch**：`project --incremental [--cache-dir DIR] [--jobs N]`、
  `--watch [--interval S]`（`watch_project` 可编程）；`bundle --incremental
  [--cache-dir DIR] [--jobs N]`（按合并源码/资源/选项哈希缓存输出）；
  `compile --listing [FILE]` 输出字节码偏移/源码行号/反汇编 listing。
- **`bundle` 支持 `.prj` / `.prv` 输入**：展开工程/应用清单的 `.lsp`/`.prj`
  源码与 `.dcl`/`.txt`/`.fas` 等资源；缺失资源降级为 warning 跳过；包自身
  命名空间 `(require 'pkg:*)` 视为已提供；未解析库引用降级为 warning。
- **静态诊断**：`check` 的 `.lsp` 检查新增带行列范围的 AST 级 warning——
  未定义函数、实参数量不匹配、可能未绑定变量、未使用变量、重复定义、危险调用
  （`compiler/diagnostics.py`）。
- **VLISP 内建扩展**（`engine/src/builtins.lisp`）：`vl-string-search` /
  `vl-string-subst` / `vl-string-trim` / `vl-string->list` / `vl-list->string` /
  `vl-position` / `vl-every` / `vl-some` / `vl-remove-if(-not)` / `wcmatch` /
  `vl-catch-all-apply` / `vl-catch-all-error-p(-message)` /
  `vl-prin1-to-string` / `vl-princ-to-string` / `vl-symbol-name(-value)`。
- `scripts/package_matrix.py`：@lisp packages 全量 bundle/编译兼容性矩阵报告。
- **真 FAS 字节码虚拟机**（`compiler/fas_vm.py`）：直接解码/执行 seg0 指令流与
  seg1 顶层模块代码（算术/控制流/循环/递归/列表/字符串/闭包/`apply`/`mapcar`/
  `kwote`/`let`/变参 与常用 VLISP 内建），不再经反编译；`run`/`test` 对
  `.fas`/`.zelx`/`.vlx` 默认走 FAS VM；新增 `atlispcc vm <file> [--eval ...]
  [--diff SOURCE] [--json]`。VM 内建 `princ/strcat/strlen/substr/strcase/
  itoa/atoi/atof/strcase/wcmatch/vl-string-*/vl-list->string/
  vl-position/vl-every/vl-some/vl-remove-if*/vl-catch-all-*/assert*` 等。
- **优化器语义差分**（`compiler/optdiff.py`）：`atlispcc optdiff <source>
  [--eval ...] [--levels 0,1,2,3] [--fuzz N --seed S]` 编译多优化级别并用 FAS VM
  对比结果/输出；`roundtrip --opt-all` 逐级往返，`roundtrip --eval ...` 增加
  原源码 vs 反编译源码的 VM 语义等价校验。
- **精确源码位置诊断**：parser 为 AST 节点记录 line/column/end_line/end_column；
  `static_diagnostics_detailed()` 输出结构化 warning（`undefined-function` /
  `too-few/many-arguments` / `possibly-unbound-variable` / `unused-variable` /
  `duplicate-definition` / `dangerous-call/command`）；`check --json` 增加
  `warning_details`/`error_details`，`check --sarif` 的 `physicalLocation.region`
  带真实行列范围；`compile --listing` 增加表达式级 `source_line/column` →
  `bytecode_offset` 映射与顶层形式列/偏移、模块反汇编。
- **工作区构建**（`compiler/workspace_cmd.py`）：`atlispcc build --workspace
  DIR [-o OUT] [--incremental] [--cache-dir DIR] [--jobs N] [--clean]
  [--no-lib] [--dry-run] [--json]` 解析 packages/*/pkg.lsp 与 lib/src 依赖图
  （包/库节点、边、拓扑顺序、环检测），共享按源码/选项/编译器版本哈希的缓存，
  跨包同名源文件缓存键不冲突。
- **`bundle --split-dir DIR`**：按源文件拆分编译为独立 `.fas`（lib/<ns>/...
  与 <pkg>/...），复制资源并输出 `manifest.json`（模块/加载顺序/资源/编译记录），
  不再强制合并成单个 FAS。
- **`link --merge-top-level` 控制流合并**：支持 `if`/`while`/`cond`/`let` 等
  模块代码（分支相对偏移重定位），并修复混合输入函数的参数/常量/调用槽映射
  （module_id/常量 gvar 解析、合并符号表重复槽）。
- **反编译收敛**：ControlFlowAnalyzer 识别嵌套 DEFUN（kwote lambda/内嵌 defun）
  并从宿主函数体剔除嵌套块、保留宿主剩余体（不再泄漏为顶层 c:init_tail）；
  顶层裸原子/空形式清理、空循环/分支补 nil、Unicode `\U+XXXX` 解码；符号名
  允许 `$`/`#`；quote 数据不再做特殊形式 arity 检查；`tests/atlisp_u.lsp`
  roundtrip 达到 PASS（validate/再编译/缺 defun/缺字符串均通过）。
- **packages 全量验证工具**：`scripts/packages_compare.py`（CAD golden seg0+seg1+
  nsyms 对拍矩阵，缺失 golden 计入 missing_golden）；`package_matrix.py --check`
  对实际构建的 FAS/VLX 运行 `check_file`。

- 反编译语义修复：混合/多函数 stub 参数名（module_id 参数槽 + `_stub_extended_gvar`
  补齐）、模块代码字符串/参数 module_id 槽（含布局冲突回退）、符号名保留
  `* ! ^ ~ # $`、保留全部 DEFUN（不再按命令可达性裁剪）、`extract_stub_function_names`
  优先 resource `function_catalog`、顶层表达式 + roundtrip docstring 过滤与源码
  validate 降级为 WARN；`roundtrip` 对 compile_src 16 项与 platform.lsp 全通过。

### Fixed

- 宽格式 USUBR/FUNC 判定统一：`sym_count`/`len(symtab.entries) > 256` 时
  即使 `nsyms <= 256` 也使用 5/6 字节宽格式（`patch.py`、`fas_verify.py`、
  `use_short_subr`、`asm/assembler.py`），修复 at-cnc/at-hatch/at-text 等
  8 个真实 package 文件的字节码误解析/验证失败；packages 645/645 编译通过。
- `fas_verify` 对空模块（纯注释/空文件）放行；符号操作数范围按
  `max(nsyms, 资源符号槽数)` 校验。

## [0.3.0] — 2026-12-18

### Added

- `atlispcc check` / `atlispcc verify`：统一的源码与产物安全检查门禁。
  支持 `.lsp`（validate + 编译 + 字节码验证）、`.fas`（`verify_fas`）、
  `.zelx`（恢复 FAS 后验证）、`.vlx`（结构校验 + 逐 FAS 成员验证），
  输出文本 / JSON / SARIF 2.1.0，`--strict` 将 warning 视为失败，`--report` 写报告。
- `atlispcc bundle`：包级依赖解析与自包含打包。递归解析 `pkg.lsp` 的
  `:REQUIRED` / `:DEPENDS-ON` 依赖包（`--search-path`）、`(require 'ns:*)`
  函数库命名空间（`--lib-root`，默认自动探测 `../lib/src`）、已解析的
  `(require ...)` 中和为 `(progn nil)`，合并源码编译为 `.fas` 或打包为
  VRTLIB-1 `.vlx`（资源文件一并入包），支持 `--format vlx|fas|both`、
  `--dry-run`、`--keep-source`、`--json`/`--report`。
- `atlispcc run` / `atlispcc test`：基于 `engine/`（SBCL）的无 CAD 执行与测试。
  `run` 支持多文件、`--eval EXPR`、`--print`；`test` 逐文件独立执行并支持
  `--json`/`--stop-on-error`/`--timeout`。引擎新增内建
  `error` / `assert` / `assert-true` / `assert-nil` / `assert-equal`。
- **反编译保留顶层表达式**：从 seg1 模块代码还原顶层 `setq`/`set`/`princ`/
  `if`/`while`/`progn` 等表达式（含常量引用 `'(a b c)`、函数注册跳过、
  顶层引用函数保留），`decompile → compile` 语义闭环；`roundtrip` 默认
  改走 CLI 管线并验证反编译产物可再次编译（`--pipeline bare` 保留旧管线）。
- `parse_pkg_manifest` 增加 `required` 字段（合并 `:REQUIRED` / `:DEPENDS-ON`）。
- `atlispcc link --merge-top-level`：合并 `.fas` 的**顶层表达式**（seg1 模块代码）：
  切分 INI_DONE 之后的模块代码、剥离注册组、按合并后的模块 gvar 表重映射槽位，
  再在函数注册之后回插顶层语句。支持线性顶层语句（`setq`/`princ`/普通调用）；
  含 `if`/`while`/`let`/命令注册等复杂模块代码时明确报错（不静默丢弃）。不带该
  选项时保持原行为（只合并函数体）并告警“顶层表达式被丢弃”。
- `atlispcc merge <a.lsp> <b.lsp> [...] -o merged.fas`：源码级合并，按命令行顺序拼接后
  一次编译，**保留顶层表达式**（`link` 只合并函数体）。支持 `--keep-source` 导出合并后的
  `.lsp`、`-O`、`--encoding`、`--report`、`--date/--salt`。`.fas` 输入默认拒收（反编译
  不保留顶层表达式），确需合并函数体时显式加 `--allow-lossy-fas`。

### Fixed

- 反编译紧凑 stub 字符串常量：函数表 GVARINIT 的原子 `STRING` module_id 槽
  纳入 `build_module_id_slots`（带布局冲突回退），修复混合文件中成对/多个字符串
  常量（如 `11_top_level.lsp` 的 `"Hello from lib!"`）误解析为其它字符串的问题。
- `core.fas_core.build_mvar_tables` 模块代码起点识别：支持 1 字节长度
  （`32 00 32 <len8>`）与 32 位长度（`32 00 33 <len32>`）两种代码引用编码，
  避免小模块代码被当资源流解析污染 GVARINIT 表。

### Documentation

- Added `README.en.md` (English) and a language switcher in both READMEs.
- `README.md` 补充 `check`/`verify`、`run`/`test`、`bundle` 与反编译顶层表达式说明。

## [0.2.1] — 2026-11-01

### Performance

- 符号表大小写不敏感查找改为预建索引（`SymbolTable._ci_index` /
  `has_case_insensitive`）：`atlisp_u` 编译 13.0 s → 2.96 s（整体约 4×）。
- `is_builtin` 的内建名集合改为模块级预计算（原先每次调用重建 152 项集合）。
- 符号收集：`_SeenList` 维护 upper 集合、共享参数判定复用循环外构建的映射，
  去掉逐符号全表扫描。
- 模块代码：提升 defun 的跳过数与 mid 计数改前缀和，`_has_mid` 不再切片求和。
- 补丁阶段：`_res_slot_of` 预建末次出现索引，不再线性扫描 `symbol_slots`。
- 反汇编符号计数一次预计算（195 KB 4.3 s → 1.1 s）；
  `disasm` 复用布局探测阶段的指令表。
- 反编译 `is_compact_stub` 缓存键去掉未参与判定的 `sym_count`（1.93 s → 1.63 s）。
- 写盘只加密一次（`build_trailer(return_ciphertext=True)`）。

### Added

- `atlispcc --version`。
- `decompiler.detect_layout()` / `detect_layout_bytes()`：按函数前导的 `5c`/`05`
  局部变量指令 + DEFUN 头（UNK 计数兜底）判定紧凑/自包含布局；
  `use_short_subr`、反编译器、链接器、`info` 统一使用（小型紧凑 stub 不再误报）。
- `build-vlx --prv --json` / `--report <path>`：结构化打包报告。
- `scripts/cad_verify_vlx.py --remote-file/--wait`：SMB 目录缓存导致看不到新文件时，
  复用已可见文件名并在放弃前重试；探针目录改为持久隐藏目录，加载前
  `vl-unload-vlx` 卸载同名应用，COM 忙/无文档自动重试。
- `.prj` 的 `:MERGED` 输出名与源模块同名时自动改名为 `<NAME>_merged.fas` 并告警。
- `info` 的「格式」字段改用 DEFUN 头启发式判定（原先固定输出 compact-stub）。
- `build-vlx` 拒绝重复成员名；`build-vlx --prv` 与位置参数同用时报错；
  `project <file.prv>` 提示改用 `build-vlx --prv`。
- `--salt` 显式盐长度限制在 6..10（否则读取端 `find_key` 无法定位）。
- `requires-python` 下限由 3.8 提到 3.10（与 CI 矩阵和 mypy 配置一致）。

### Fixed

- 同源码同参数构建的可复现性覆盖 `build-vlx` 的 `_VLX` 导出桩编译。

## [0.2.0] — 2026-11-01

### Added

- **VLX（VRTLIB-1）打包**：`build-vlx` 按厂方容器布局写出
  `"VRTLIB-1"` 记录表（`u32 total + u16 tag + u8 name_len + NAME + payload`，
  4 字节对齐，16 字节文件尾），成员支持 `.fas`(1330) / `.dcl`(1350) /
  文本(1335) / `.dvb`(1340)，成员 payload 与独立产物逐字节相同。
- **`unpack-vlx` 子命令**：解包成员、`--list` 列成员、`--stub` 生成
  `(load "NAME")` 加载桩、默认结构校验（LOAD 记录 / tag / 重名 / 空 payload /
  对齐）与目录穿越防护。
- **`info <.vlx>`**：打印文件尾偏移、LOAD 规格、成员 tag/大小/偏移，支持
  `--encoding` 与 `--json`。
- **`.prv` 打包**：`build-vlx --prv app.prv` 读 Visual LISP 应用规范
  （`:load-file-list` 的 `:lsp`/`:fas`/`:prj`/`:dcl`、`:require-file-list`、
  `:protected` / `:active-x` / `:separate-namespace` / `:optimization` / `:target`），
  `:lsp` 现场编译，`:prj` 先编译工程。
- **`project <.prj>`**：编译 Visual LISP 工程文件（`:OWN-LIST`、`:REQUIRE`、
  `:LOAD`、`:PROJECT-KEYS`、`:FAS-DIRECTORY`、`:MERGED` 链接），支持目录递归、
  无扩展名补 `.lsp`、通配符与 Windows 反斜杠路径。
- **可复现构建**：`compile` / `link` / `project` / `asm` 新增
  `--date M/D/YY` 与 `--salt deterministic|seed:<n>|hex:<bytes>|<int>`；
  同源码同参数产出逐字节一致的 `.fas`。
- `docs/vlx-format.md`：VRTLIB-1 容器、LOAD 规格与校验规则。
- `scripts/cad_verify_vlx.py`：CAD 真机验证 —— 生成探针 VLX、`(load "…")`、
  断言导出函数可用且未导出函数隔离（AutoCAD 24.1s 实测通过）。

### Changed

- 容器尾部的盐改为厂方生成规则（ANSI-C LCG `random&`）：长度 6~10、
  字节域 `1..255`（不含 `0x00`）、相邻不重复、逆序写出。
- `build-vlx` 的 `--export` 改为编译 `_VLX` 导出桩并排进 LOAD 清单；
  移除从未接线的 `--package` 参数。
- `info` 支持 `.vlx` 输入；`unpack-vlx` 成员名按 `--encoding` 编码/解码。

### Performance

- 反汇编符号解析改用一次性计数表（原先逐指令 `list.count`，O(n²)）：
  195 KB FAS 反汇编 4.3 s → 1.1 s。
- 编译期符号收集只跑一遍，供槽序与模块注册计数共享（原先三遍）：
  `tests/atlisp_u.lsp`（312 KB）编译 13.0 s → 7.6 s。
- 符号去重改用大小写不敏感索引集合（原先线性扫描并逐项归一化）。
- 尾部加密只算一次（原先为校验 marker 加密一遍、写盘再加密一遍）。
- `disasm` 复用布局探测阶段已反汇编的指令表，不再第三次全量反汇编。

### Fixed

- `scripts/run_tests.sh` 在缺少 CAD golden `.fas` 语料时不再把
  “disasm→asm 往返”误报为失败，改为 `WARN` 跳过；`compile_src` 自检把
  `verify` 警告聚合为计数，不再刷屏。

## [0.1.35] — 2026-09-05

- lib 全量 byte-identity 836/862，`--encoding gbk` 对拍基建。
