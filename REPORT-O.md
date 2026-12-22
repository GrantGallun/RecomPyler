# Worker O poker training under RecomPyler

**16 of 103 training entries run exactly under `recompyler run`.** 66 completed on stock at the chosen budget and 37 completed a verified warm run. 5 of 13 data preparation and library probes met the same exactness check.

The investigation used stock CPython 3.14 and the PGO fork in the workspace. The compatibility command was the fork’s `python -m recompyler run`. Each workload ran from a scratch copy, using the same CLI or wrapper, working directory, seed, and inputs in each mode. The fork used the already installed CPython 3.14 user site through `PYTHONPATH`. No packages were installed or downloaded. The sweep covered the six named own checkouts and the three external bot collections. Vendored copies of other bots, runtime-only modules, exports of already trained models, and tournament-only tests were excluded from the training count. Data preparation and directly called library probes have their own table.

Each successful comparison retained the exit status, raw stdout and stderr, and every created or changed application file. The harness compared SHA-256 digests of the files and checked NumPy arrays with exact equality and matching dtype where it needed to inspect archive differences. An exact result requires agreement with two stock executions and a published ready manifest before the warm invocation. Timing fields reported by a bot remain in the strict comparison. `_o_out` paths and raw receipts refer to the worker’s `.scratch` directory. The report uses the names of the Python commands shown after each interpreter prefix.

## Compiler fixes

Both fixes are in `bd60178c` on `codex/poker`.

- **Captured arguments.** Native entry moved captured parameters out of frame slots that were already initialized by `MAKE_CELL`. The first `LOAD_DEREF` then read a cleared slot. Both heads-up blueprint copies reproduced the warm access violation, and a small warm method with a generator-expression capture failed the new regression before the fix. The frame now retains the cell.
- **Interpreter stack tags.** Native side exits wrote untagged pointers for boxed values. CPython’s specialized `TO_BOOL_BOOL` retains the incoming stack word, and conditional jumps compare it to the tagged singleton. A false flag could fall through and cause the parent to advance a poker game too early. The parent then sent data with the wrong number of actions to a spawned NumPy CFR worker, which raised an index error. The new regression produced 17 where stock produced 23 before the fix. Native handoff now publishes canonical stack references for immortal objects.

The same two blueprint families were rerun with one Windows spawn worker. Parent and child outputs and generated models were compared against stock. The concurrent publication case in `test_typed_run_cli.py` also passed with three trainers sharing a cache. The probed multiprocessing children used the interpreter’s ordinary spawn command.

## Verification

- The default `tools/build_ir_fork_entry.py` build succeeded on the PGO fork after the changes.
- Both new regressions failed before the relevant fix and passed together after rebuilding.
- The five fork typed files passed in requested order with **124 passed**. Reverse order plus `tests/test_library_cli.py` reported **135 passed**.
- Stock typed and library CLI tests reported **93 passed, 42 skipped**. The fork-only native DLL import produced a Windows entry-point diagnostic on stock and pytest exited zero.
- The full stock survey did not finish. Its partial log is retained in scratch.

## Training and solver inventory

| Bot | Entry and small budget | Dependencies | Stock | Fork | First | Warm | Exact | Warm vs stock | Finding |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| codex-bot-snapshot | `train_blueprint.py --iterations 24 --samples 4 --seed 42 --output _o_out/blue.json` | NumPy, Numba | OK | OK | OK | OK | — | — | Only metadata.seconds changed. The nodes matched. |
| codex-bot-snapshot | `train_counter_policy.py --iterations 2 --seconds 20 --seed 42 --runouts 2 --output _o_out/counter.json --report _o_out/counter-report.json` | NumPy, Numba | Exit 1 | — | — | — | — | — | This snapshot lacks results/external-sources/Dushyant-Betala/brain.py. |
| codex-bot-snapshot | `train_hand_potential.py --samples 64 --seconds 1 --seed 42 --output _o_out/hand.npz --metadata _o_out/hand.json` | NumPy, Numba | OK | OK | OK | OK | — | — | Repeated stock emitted training and inference timing in the report and archive metadata. |
| codex-bot-snapshot | `train_preflop.py --samples 64 --seconds 15 --seed 42 --output _o_out/pre.npz` | NumPy, Numba | OK | OK | OK | OK | — | — | Repeated stock emitted elapsed seconds in the preflop metadata and stdout. |
| codex-bot-snapshot | `worker_o_snap-response.py` | NumPy, Numba | Exit 1 | — | — | — | — | — | This snapshot lacks results/external-sources/Dushyant-Betala/brain.py. |
| Dhanush006_ssd-heads-up-poker | `tools/train_oppmodel.py --data .scratch/inputs/dhanush-data.npz --folds 2 --out _o_out/oppmodel.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | — |
| Dhanush006_ssd-heads-up-poker | `tools/build_preflop.py` | NumPy, Numba | Skipped | — | — | — | — | — | Hard-coded eight-worker pool exceeds worker O’s correctness load cap. |
| Juan-Sett_HeadsUpBot | `tools/build_preflop.py --sims 2 --jobs 1 --pass1-only --limit 128 --seed 42 --out _o_out/pre.npz` | Python and bot evaluator | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| Juan-Sett_HeadsUpBot | `tools/tune.py --seeds 1 --jobs 1 --seed-base worker-o` | Python and bot evaluator | Skipped | — | — | — | — | — | Search evaluates a fixed whole match. No deal-budget CLI switch. |
| LaserRyan_Heads-Up-Poker | `tools/build_preflop_table.py 1` | Python and bot evaluator | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| Tanu1007_heads-up-bundle | `training/train.py worker_o --minutes 0.02 --threads 1 --chunk 8 --eval-every 9999` | NumPy, Numba | Exit 1 | — | — | — | — | — | The training/cache/tables.npz feature input is absent. |
| abzf0_heads-up-dt26 | `training/train.py --iterations 1 --deals 2 --seeds 1 --opponents random --rng-seed 42 --output _o_out/params` | Python, local judge | Skipped | — | — | — | — | — | POSIX-only os.killpg/SIGKILL in local server cleanup. Windows run would orphan HTTP child processes. |
| awojinrin_xplore-heads-up-poker-bot | `lab/gen_preflop.py 1 1` | Python and bot evaluator | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| awojinrin_xplore-heads-up-poker-bot | `lab/tune.py 1 2 1` | Python and bot evaluator | OK | OK | OK | Unverified | — | — | The second invocation completed before a ready manifest was observed. |
| snr2753423_heads-up-bot | `scripts/build_preflop_table.py` | Python and bot evaluator | Skipped | — | — | — | — | — | Fixed full-card-combination and per-hand sampling budgets are passed to spawned workers. |
| vignesh-nagarajan-vn_ShortStack-Poker | `tools/build_preflop_table.py --samples 1 --workers 1` | Python and bot evaluator | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| vignesh-nagarajan-vn_ShortStack-Poker | `sim/tune.py --rounds 1 --seeds 11 --deals 1 --workers 1` | Python and bot evaluator | OK | OK | OK | OK | Yes | — | — |
| 100RandomHumans_Datathon-2026 | `ITERS_EQ=32 PARALLEL=1 gto/offline/train_all.py eq0` | NumPy, Numba | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| 100RandomHumans_Datathon-2026 | `ITERS=32 gto/offline/exploit.py train eq` | NumPy, Numba | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| 100RandomHumans_Datathon-2026 | `ITERS=32 gto/offline/train.py eq0` | NumPy, Numba | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| 100RandomHumans_Datathon-2026 | `ITERS_EQ=32 PARALLEL=1 v1/gto/offline/train_all.py eq0` | NumPy, Numba | Exit 1 | — | — | — | — | — | failed: ['eq0'] |
| 100RandomHumans_Datathon-2026 | `ITERS=32 v1/gto/offline/train.py eq0` | NumPy, Numba | Exit 1 | — | — | — | — | — | ValueError: list.index(x): x not in list |
| Aditi6301_rangehunter | `offline/preflop.py` | NumPy, Numba | Skipped | — | — | — | — | — | Fixed full preflop table loop and design-table dependency, with no budget parameter through its script entry. |
| Aditi6301_rangehunter | `offline/tune.py 0.01 2` | NumPy, Numba | Exit 1 | — | — | — | — | — | The tuning pool expects a sibling pokerbot/agent.py absent from the checked-out bot. |
| AriCommits_Poker-Bot | `scripts/build_preflop_table.py --hands 128 --seed 42 --out _o_out/pre.json` | Python and bot evaluator | OK | OK | OK | — | — | — | The four-mode comparison did not finish. |
| DiegoAC06_heads-up-green-fn | `PYTHON_CPU_COUNT=1 tools/build_preflop.py --trials 1` | Python and bot evaluator | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| EmptyDeck_tamu-datathon-2026-headsup | `dev/cfr/fit_buckets.py 256 4 4` | NumPy, native solver | Exit 1 | — | — | — | — | — | The checkout lacks the native solver executable required to generate training features. |
| Fargield_td26-poker-bot-v2 | `tools/train.py --iterations 1 --deals 2 --workers 1 --no-luis --holdout-every 100 --holdout-deals 2` | Python, local judge | Timeout | — | — | — | — | — | The full local evaluation panel exceeded the 35-second cap with the one-iteration and two-deal CLI budget. |
| Prunuus_heads-up | `train/mccfr.py --deals .scratch/inputs/prunuus --iterations 8 --threads 1 --eval-rows 2 --seed 42 --out _o_out/cfr.npz` | NumPy, Numba | OK | OK | OK | Unverified | — | — | The second invocation completed before a ready manifest was observed. |
| Prunuus_heads-up | `train/fit_buckets.py --per-street 256 --iters 2 --validate 0 --workers 1 --seed 42 --out _o_out/buckets.npz` | NumPy, Numba | OK | OK | OK | — | — | — | The first reduced budget starved conditional quantile buckets. |
| Prunuus_heads-up | `train/build_preflop.py --rollouts 1 --workers 1 --seed 42 --out _o_out/pre.npz` | NumPy, Numba | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| Prunuus_heads-up | `train/fit_range_model.py --spots 4 --workers 1 --seed 42 --out _o_out/range.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | — |
| Prunuus_heads-up | `sim/tune.py --budget 1 --seeds 1 --deals 2 --workers 1 --rng-seed 42 --out _o_out/tune.jsonl` | NumPy, Numba | Exit 1 | — | — | — | — | — | AttributeError: module 'os' has no attribute 'getloadavg' |
| RanvirAgarwal_poker_bot | `training/train.py --iterations 80 --checkpoint _o_out/policy.pkl --log-interval 81` | Python | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| RanvirAgarwal_poker_bot | `training/run_kuhn_benchmark.py` | Python | OK | OK | OK | OK | Yes | — | — |
| Risus-Pieces_sooz-pokerbot | `lab/build_preflop.py --samples 1 --workers 1` | Python and bot evaluator | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| Risus-Pieces_sooz-pokerbot | `lab/tune.py {} 1 2` | Python and bot evaluator | OK | OK | OK | OK | Yes | — | — |
| SahithReddy-GitHub_poker-bot-tamu-datathon | `PYTHON_CPU_COUNT=1 scripts/build_preflop_table.py --trials 1` | Python and bot evaluator | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| Solomon1493_heads-up-bot | `tune.py sweep --trials 1 --seeds 1 --deals 2 --finalists 1 --workers 1 --sweep-seed 42` | Python and bot evaluator | Exit 1 | — | — | — | — | — | PermissionError: [WinError 32] The process cannot access the file because it is being used by another process: 'D:\\Code\\Datathon\\recompyler-codex-20261111\\codex-poker\\.scratch\\bots\\external-bots-new2\\Solomon1493_heads-up-b |
| Utsavdotcom_aura-farmer | `PYTHON_CPU_COUNT=1 worker_o_utsav-pre.py` | Python and bot evaluator | OK | OK | OK | — | — | — | The four-mode comparison did not finish. |
| aashrithtutuku02-stack_rangerunner-plo5 | `train_preflop.py --samples 1 --output _o_out/pre.npz` | NumPy, Numba | OK | OK | OK | Unverified | — | — | The calibration arrays matched. Progress prints elapsed seconds for each chunk. Warm publication was unverified. |
| aashrithtutuku02-stack_rangerunner-plo5 | `tune_models.py --deals 2 --output _o_out/prior` | NumPy, Numba | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| andrewv426_timecasters-pokerbot | `tools/build_preflop.py --trials 1 --output _o_out/pre.npz` | Python and bot evaluator | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| aurora-quantitative-group_Aurora-Poker-Bot | `train/train_blueprint.py --iters 8 --threads 1 --seed 42 --raw _o_out/raw.bin --out _o_out/blue.npz` | NumPy, native C compiler | Exit 1 | — | — | — | — | — | The training driver requires gcc and its native trainer. Stock failed at process creation. |
| aurora-quantitative-group_Aurora-Poker-Bot | `train/build_preflop.py --runouts 1 --procs 1` | NumPy, native C | Exit 1 | — | — | — | — | — | The script’s native evaluator did not load and p5_preflop_equity was unavailable. |
| aurora-quantitative-group_Aurora-Poker-Bot | `train/train_rnr.py --iters 8 --threads 1 --eval-deals 4` | NumPy, native C compiler | Exit 1 | — | — | — | — | — | The training data’s blueprint_raw.bin.json metadata is absent. |
| dunlapjack_poker-bot | `tools/build_cfr.py --buckets 3 --deals 45 --iters 4 --seed 7 --out _o_out/cfr.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | — |
| for265_tamu | `training/agent3/cfr.py --bench --workers 1` | NumPy, Numba | Exit 1 | Exit 1 | Exit 1 | Exit 1 | — | — | training/agent3/out/edges.npz is absent. |
| ghodkeadityarao-tamu_twostack-poker-bot | `tools/gen_preflop.py 1 1` | Python and bot evaluator | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| godharakesh_team_max | `offline/drl/train.py --steps 2` | PyTorch, CUDA | Skipped | — | — | — | — | — | Hard-coded CUDA engine and allocation. |
| godharakesh_team_max | `offline/mccfr_jit.py .scratch/inputs/god-deals2.npz 80 1 _o_out/god-jit.pkl` | NumPy, Numba | OK | OK | OK | OK | — | — | The training pickle matched. Progress prints elapsed seconds. |
| godharakesh_team_max | `offline/mccfr.py .scratch/inputs/god-deals2.npz 80 _o_out/god.pkl 1` | NumPy | OK | OK | OK | OK | Yes | — | — |
| godharakesh_team_max | `offline/rnr_jit.py .scratch/inputs/god-deals2.npz nit 0.5 80 1 _o_out/rnr.pkl` | NumPy, Numba | OK | OK | OK | OK | — | — | The training pickle matched. Progress prints elapsed seconds. |
| ieuze_datathon26-heads-up | `dev/tune.py agent.py --seeds 1 --deals 2 --pool base:random --jobs 1` | Python and bot evaluator | Exit 1 | — | — | — | — | — | ValueError: not enough values to unpack (expected 2, got 1) |
| jbailey117_poker-bot | `tools/train_xgb.py --device cpu --minutes 0.03 --patience 1 --set-size 2 --out _o_out` | NumPy, XGBoost | Exit 1 | — | — | — | — | — | CPU XGBoost is available. The data/raw/run1/meta.json training shard is absent. |
| karammasad_pokerMAKK | `bots/m4_learned/train/train.py --data .scratch/inputs/karam-learned.npz --epochs 1 --batch 8 --out _o_out/learned-model.npz` | NumPy | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| karammasad_pokerMAKK | `bots/m1_equity/build_preflop.py --samples 2 --limit 128 --out _o_out/pre.json` | NumPy, Numba | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| karammasad_pokerMAKK | `worker_o_karam-m2.py bots/m2_cfr/train/mccfr.py --iterations 80 --out _o_out/m2.json` | Python | OK | OK | OK | OK | Yes | — | — |
| karammasad_pokerMAKK | `bots/mccfr/train/solver.py --iterations 3 --seed worker-o --node-limit 250 --out _o_out/cfr.json` | NumPy, Numba | OK | OK | OK | OK | — | — | The model policy matched. The artifact and progress text record training seconds. |
| karammasad_pokerMAKK | `bots/m5_counterplay/train/train_preflop.py` | NumPy, Numba | Skipped | — | — | — | — | — | Hard-coded full-table budget and absolute /tmp output path. No small CLI or separable training function. |
| ritiknaik_datathon | `train/fit_preflop.py --hands 128 --samples 4 --seed 42` | NumPy, Numba | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| ritiknaik_datathon | `train/selfplay.py --opp random --deals 2 --seed 42` | NumPy, Numba | OK | OK | OK | OK | Yes | — | — |
| ritiknaik_datathon | `train/tune.py --iters 2 --deals 2 --seed 42 --procs 1 --out _o_out/tune.json` | NumPy, Numba | OK | OK | OK | Unverified | — | — | The second invocation completed before a ready manifest was observed. |
| rjlopez8-rgb_HeadsUpBot | `solver/cfr.py --K 3 --iters 2 --every 2 --out _o_out/strategy.npz` | NumPy, Numba | Exit 1 | — | — | — | — | — | The solver/data/deals_a.npz training set is absent. |
| rjlopez8-rgb_HeadsUpBot | `solver/best_response.py --data a --K 3 --state solver/data/strategy.npz --out _o_out/br.npz` | NumPy, Numba | Skipped | — | — | — | — | — | No required deal/features dataset or CFR checkpoint in checkout. |
| rjlopez8-rgb_HeadsUpBot | `lab/tune.py --cands 1 --deals 2 --seeds 1 --rseed 42` | NumPy, Numba | Exit 1 | — | — | — | — | — | ValueError: cannot find context for 'fork' |
| rjlopez8-rgb_HeadsUpBot | `lab/tune_x.py --cands 1 --rounds 1 --seeds 1 --deals 2 --rseed 42` | NumPy, Numba | Exit 1 | — | — | — | — | — | ValueError: cannot find context for 'fork' |
| sapyao_heads-up | `tools/fit_preflop.py --hands 128 --samples 4 --seed 42 --out _o_out/pre.json` | Python and bot evaluator | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| Aniket-tamu_heads-up-bundle | `dev/cfr/train.py --minutes 0.002 --epoch-sec 0.05 --threads 1 --seed 42 --max-trav 16 --eval-every 0 --ckpt-every 0 --ckpt _o_out/checkpoint` | NumPy, native C compiler | Exit 1 | — | — | — | — | — | The stock script’s external native build command failed with WinError 2. |
| Aniket-tamu_heads-up-bundle | `dev/build_preflop.py --samples 1 --band-samples 1 --workers 1` | NumPy, native C compiler | Skipped | — | — | — | — | — | Uses multiprocessing.get_context('fork'), which is unavailable on Windows. |
| ArmaanMediratta_heads-up-bundle | `dev/build_preflop_table.py --samples 1 --seed 42` | Python and bot evaluator | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| Dushyant-Betala_heads-up-bundle | `training/train.py worker_o --minutes 0.02 --threads 1 --chunk 8 --eval-every 9999` | NumPy, Numba | Exit 1 | — | — | — | — | — | The training/cache/tables.npz feature input is absent. |
| Dushyant-Betala_unlimited | `training/train.py worker_o --minutes 0.02 --threads 1 --chunk 8 --eval-every 9999` | NumPy, Numba | Exit 1 | — | — | — | — | — | The training/cache/tables.npz feature input is absent. |
| PayneAM_heads-up-bundle | `ITERS_EQ=32 PARALLEL=1 gto/offline/train_all.py eq0` | NumPy, Numba | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| PayneAM_heads-up-bundle | `ITERS=32 gto/offline/exploit.py train eq` | NumPy, Numba | OK | — | — | — | — | — | The four-mode comparison did not finish. |
| PayneAM_heads-up-bundle | `ITERS=32 gto/offline/train.py eq0` | NumPy, Numba | OK | Exit 0xc0000005 | Exit 0xc0000005 | — | — | — | The four-mode comparison did not finish. |
| dimi1729_2026_datathon_poker | `tools/build_preflop_table.py --trials 1 --workers 1 --seed 42` | Python and bot evaluator | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| dpro10_datathon-poker | `dev/cfr/fit_buckets.py 256 4 4` | NumPy, native solver | Exit 1 | — | — | — | — | — | The checkout lacks the native solver executable required to generate training features. |
| jait-mukkamalla_tamu-datathon-poker-bot-challenge | `tools/build_preflop.py --samples 2 --limit 128 --workers 1 --out _o_out/pre.npz` | Python and bot evaluator | OK | OK | OK | OK | — | — | Stdout differs. Created and changed artifacts matched. |
| malki-aal_heads-up-bundle | `train_equity.py --states 16 --rollouts 2 --validation 8 --validation-rollouts 2 --epochs 1 --workers 1 --seed 42 --output _o_out/equity.npz` | NumPy, Numba, scikit-learn | OK | OK | OK | Unverified | — | — | The second invocation completed before a ready manifest was observed. |
| malki-aal_heads-up-bundle | `train_preflop.py --states 12 --rollouts 2 --validation 4 --validation-rollouts 2 --output _o_out/pre.npz` | NumPy, Numba | OK | OK | OK | Unverified | — | — | The second invocation completed before a ready manifest was observed. |
| malki-aal_heads-up-bundle | `train_turn_value.py --batches 3 --deals-per-batch 32 --rollouts 8 --workers 1 --seed 42 --output _o_out/turn.npz` | NumPy, Numba, scikit-learn | OK | OK | OK | Unverified | — | — | The second invocation completed before a ready manifest was observed. |
| heads-up-bot | `train_blueprint.py --iterations 24 --samples 4 --seed 42 --output _o_out/blue.json` | NumPy, Numba | OK | OK | OK | OK | — | — | Only metadata.seconds changed on repeated stock and between modes. Nodes and their values matched. |
| heads-up-bot | `train_counter_policy.py --iterations 2 --seconds 20 --seed 42 --runouts 2 --output _o_out/counter.json --report _o_out/counter-report.json` | NumPy, Numba | OK | OK | OK | OK | — | — | Repeated stock differed in elapsed seconds in stdout, the report, and the policy metadata. |
| heads-up-bot | `train_hand_potential.py --samples 64 --seconds 1 --seed 42 --output _o_out/hand.npz --metadata _o_out/hand.json` | NumPy, Numba | OK | OK | OK | OK | — | — | Repeated stock emitted training and inference timing in the report and archive metadata. |
| heads-up-bot | `train_preflop.py --samples 64 --seconds 15 --seed 42 --output _o_out/pre.npz` | NumPy, Numba | OK | OK | OK | OK | — | — | Repeated stock emitted elapsed seconds in the preflop metadata and stdout. |
| heads-up-bot | `worker_o_own-response.py` | NumPy, Numba | OK | OK | OK | OK | — | — | The same fixed two-iteration model recorded different elapsed seconds on stock. |
| heads-up-bot | `train_value_student.py --train results/student/train-A1-512.npz --validation results/student/validation-B1-128.npz --output _o_out/student.npz --seed 42 --backend cpu --max-epochs 1 --patience 1 --batch-size 64` | NumPy | OK | OK | OK | OK | — | — | The model archive and metrics JSON embed seconds. The reported loss and learned arrays matched. |
| heads-up-bot-claude | `tools/train_blueprint.py --iters 2 --deals 24 --chunks 1 --pools 1 --workers 1 --br-every 100 --out _o_out/blue.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | Identical generated deal chunks preloaded in each mode. |
| heads-up-bot-claude | `tools/train_blueprint2.py --iters 2 --deals 24 --chunks 1 --per-task 1 --pools 1 --workers 1 --br-every 100 --ckpt-every 2 --ckpt _o_out/checkpoint.npz --out _o_out/blue2.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | — |
| heads-up-bot-claude | `tools/train_blueprint3.py --iters 2 --batch 24` | NumPy, PyTorch, CUDA | Skipped | — | — | — | — | — | Hard-coded CUDA path. |
| heads-up-bot-claude | `tools/train_blueprint_gpu.py --iters 2 --chunks 1` | NumPy, PyTorch, CUDA | Skipped | — | — | — | — | — | Hard-coded CUDA path. |
| heads-up-bot-claude | `worker_o_claude-river.py` | NumPy, PyTorch | Timeout | — | — | — | — | — | The real CPU solver fixture exceeded the 50-second cutoff on stock. |
| heads-up-bot-claude | `tools/train_rnr.py --smoke --out _o_out/rnr.npz --ckpt _o_out/rnr-checkpoint.npz` | NumPy, PyTorch | OK | OK | OK | Unverified | — | — | The CPU smoke path trained and wrote its artifacts. Stdout contains timed progress and completion. Warm publication was unverified. |
| heads-up-bot-claude | `worker_o_claude-turn.py` | NumPy, PyTorch | Timeout | — | — | — | — | — | The real CPU solver fixture exceeded the 55-second cutoff on stock. |
| heads-up-bot-lab | `tools/train_blueprint.py --iters 2 --deals 24 --chunks 1 --pools 1 --workers 1 --br-every 100 --out _o_out/blue.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | — |
| heads-up-bot-lab | `tools/train_blueprint2.py --iters 2 --deals 24 --chunks 1 --per-task 1 --pools 1 --workers 1 --br-every 100 --out _o_out/blue2.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | Identical generated deal chunks preloaded in each mode. |
| heads-up-bot-lab | `fit_portfolio.py results/development --output _o_out/portfolio.json` | NumPy | OK | OK | OK | OK | Yes | — | — |
| heads-up-bot-lab | `worker_o_lab-river.py` | NumPy, Numba | OK | OK | OK | Unverified | — | — | Runs the Python CFR kernel on a seeded real river subgame. Warm publication was unverified. |
| heads-up-bot-lab | `worker_o_lab-river-nb.py` | NumPy, Numba | OK | OK | OK | Unverified | — | — | Runs the Numba CFR kernel through the river solver on the same seeded ranges. Warm publication was unverified. |
| heads-up-bot-response | `tools/train_blueprint.py --iters 2 --deals 24 --chunks 1 --pools 1 --workers 1 --br-every 100 --out _o_out/blue.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | Identical generated deal chunks preloaded in each mode. |
| heads-up-bot-response | `tools/train_blueprint2.py --iters 2 --deals 24 --chunks 1 --per-task 1 --pools 1 --workers 1 --br-every 100 --out _o_out/blue2.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | Identical generated deal chunks preloaded in each mode. |
| heads-up-bot-response | `fit_portfolio.py results/repair-development-F --output _o_out/portfolio.json` | NumPy | Exit 1 | — | — | — | — | — | Available response development summaries contain other policy modes. The fit requires paired anchor, blueprint, and exploit traces. |

## Training input generation and library probes

| Bot | Entry and small budget | Dependencies | Stock | Fork | First | Warm | Exact | Warm vs stock | Finding |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Dhanush006_ssd-heads-up-poker | `tools/gen_opp_data.py --opponents 0 --deals 40 --seeds 11 --procs 1 --out _o_out/oppdata.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | — |
| 100RandomHumans_Datathon-2026 | `DEALS=64 gto/offline/gen_data.py` | NumPy, Numba | OK | OK | OK | Unverified | — | — | Elapsed generation times varied. Generated deal arrays matched. Warm publication was unverified. |
| 100RandomHumans_Datathon-2026 | `DEALS=64 v1/gto/offline/gen_data.py` | NumPy, Numba | OK | OK | OK | Unverified | — | — | Elapsed generation times varied. Generated deal arrays matched. Warm publication was unverified. |
| Prunuus_heads-up | `train/gen_deals.py --n 8 --workers 1 --seed 42 --shard-size 8 --out _o_out/deals` | NumPy, Numba | OK | OK | OK | OK | — | — | The generated arrays matched. The generator reports elapsed time and throughput. |
| aurora-quantitative-group_Aurora-Poker-Bot | `train/gen_dataset.py --deals 4 --procs 1 --seed 42 --out _o_out/deals.npz` | NumPy, native C | Exit 1 | — | — | — | — | — | The data generator requires its native C evaluator. |
| godharakesh_team_max | `offline/build_deals.py 96 _o_out/god-deals.npz` | NumPy, Numba | Exit 1 | — | — | — | — | — | A budget below its fixed chunk size supplies no shards to concatenate. |
| godharakesh_team_max | `offline/build_deals2.py 2500 _o_out/god-deals2.npz 1 1` | NumPy, Numba | OK | OK | OK | OK | — | — | The generated arrays matched. Stdout contains elapsed seconds. |
| karammasad_pokerMAKK | `bots/m4_learned/train/gen_data.py --states 8 --samples 2 --out _o_out/learned.npz` | NumPy, Numba | OK | OK | OK | OK | Yes | — | — |
| niheeth03_heads-up-poker-bot | `worker_o_niheeth-tree.py` | NumPy | OK | OK | OK | OK | Yes | — | The checkout exposes the tree builder and a runtime policy. The tree probe is a preparation check. |
| PayneAM_heads-up-bundle | `DEALS=64 gto/offline/gen_data.py` | NumPy, Numba | OK | OK | OK | Unverified | — | — | Elapsed generation times varied. Generated deal arrays matched. Warm publication was unverified. |
| heads-up-bot | `worker_o_own-cpu.py` | NumPy, native C++ | OK | OK | OK | OK | Yes | — | The feature backend is used by training and solving. The direct probe covers its native feature extraction and is a preparation check. |
| heads-up-bot-response | `worker_o_response-cpu.py` | NumPy, native C++ | OK | OK | OK | OK | Yes | — | The feature backend is used by training and solving. The direct probe covers its native feature extraction and is a preparation check. |
| plo5-dev | `tools/check_build.sh, tools/smoke_test.py` | Python and bot evaluator | Skipped | — | — | — | — | — | `tools/check_build.sh` and `tools/smoke_test.py` are build and HTTP runtime checks. No local training entry. |

## Timing

No startup-control timing receipt was available.

## Remaining work

The table records GPU-only skips, unavailable datasets and native tools, Windows process constraints, and workloads that exceeded the reduced CPU budget. Models with intentionally variable timing metadata are recorded separately from strict exact results. The bounded runs cover the commands in the table.

