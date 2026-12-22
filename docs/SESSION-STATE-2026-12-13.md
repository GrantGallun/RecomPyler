# Choosing how much state to share between jobs

December 13, 2026. Windows x64, Ryzen 7 9800X3D, CPython 3.14.4 and NumPy 2.4.4.
The portable build is `reset-1214` and the package version remains 0.2.0.

## Recommendations

| Use case | Session option | What to expect |
|---|---|---|
| Reuse models, caches and imported data | `--state shared` (default) | New script globals with shared imports |
| Reset Python helpers alongside the script | `--state local` | New local imports per job while keeping NumPy loaded |
| Require a clean interpreter or exit handlers per job | `--state process` | A separate ordinary `run` for each job |
| Only some requests need process isolation | `{"state":"process","args":["input.npy"]}` in the stream | Wait for that job to exit, then resume the parent session |
| Have idle time before live input arrives | `--preload-numpy --stats` | Import NumPy before printing `session=ready` on stderr |

For a mixed stream in PowerShell, run the following from the extracted directory with your own script and input files.

```powershell
'["first.npy"]', '{"state":"process","args":["second.npy"]}', '["third.npy"]' |
    .\recompyler.exe session --arrays --state local --preload-numpy --stats --jobs - simulation.py
```

The sender chooses which jobs require isolation. There is no speculative execution or automatic replay. A job cannot request weaker isolation than the command selected. Script stdout stays in request order, with no added framing. Use files, known reply sizes or explicit delimiters. Drain stderr when collecting statistics.

## Eight-job batches

| Workload | Fresh process for each job | Selected policy | Speedup | Wins |
|---|---:|---:|---:|---:|
| Eight local resets | 936.77 ms | 143.97 ms | 6.51x | 6/6 |
| Six local resets and two fresh processes | 858.86 ms | 318.67 ms | 2.70x | 6/6 |

These are median end-to-end times across six alternating pairs per workload. Both sides used the new build's session controller. The baseline launched a fresh interpreter for every request. Each run included startup, eight distinct JSON argument lists, all output and shutdown. Every job used AVX2 to compute 64 logistic iterations on 65,537 doubles. A local helper incremented a module counter that had to equal one. In the mixed case, jobs four and eight checked for a clean interpreter and registered an exit handler that wrote a final byte. All 192 job results matched independent stock Python processes byte for byte, including the shutdown order.

The earlier shared-only session could retain that counter and defer exit handlers until the end. For a separate stateless helper where both policies give correct results, shared mode took 1.264 ms per later job and local mode took 1.621 ms. The additional 0.357 ms includes reimporting the helper. These medians exclude the first job of each 64-job run across eight alternating pairs. All 1,024 job outputs and backend choices were checked. Costs will depend on the number and size of project modules.

## First live request

| Local mode | Launch to ready | Request to reply | Launch to reply |
|---|---:|---:|---:|
| Import on demand | 50.217 ms | 51.059 ms | 101.576 ms |
| Preload NumPy | 97.384 ms | 3.957 ms | 101.423 ms |

The client waited for the readiness message, immediately sent one job and read the entire reply. Each column reports an independent median over 12 alternating pairs. The client verified all 24 replies. Preloading moves work into startup. It helps when the process can start before requests arrive. Time to the first answer from a cold launch was essentially unchanged in this trial.

## Boundaries

The persistent interpreter reads the script once. The local policy drops newly loaded pure Python helpers beneath the script directory from the import cache. It also clears matching child attributes on retained packages. Preexisting imports, installed dependencies and package trees with native extensions can stay loaded. Other objects can retain references to old modules. Random generators, logging, global library settings, threads and exit handlers remain process state. Local reset cannot undo external effects.

The process policy reads the script from disk for each invocation. It inherits environment and file access and can still write to the same files. All jobs must be trusted. Neither mode is a sandbox. Failures stop the session without retrying completed work.

## Reproduce

Use the same stock NumPy version for the reference interpreter and the launcher.

```powershell
$exe = "dist/reset-1214/recompyler-0.2.0-win-amd64/recompyler.exe"
python tools/kernel_lab/bench_session_state.py $exe --pairs 6
python tools/kernel_lab/bench_session_state.py $exe --pairs 12 --ready
python tools/kernel_lab/bench_session_state.py $exe --pairs 8 --overhead
```

The targeted test run passed 217 tests, including 30 session tests. The ZIP passed a CRC check. The extracted launcher ran a mixed stream with user packages and bytecode writes disabled. Both AVX2 and `--no-jit` matched stock output.

ZIP SHA-256 is `2a8ac27a28688c8b24209ae72a877088bca975c89431414f451297d4579f90eb`.
