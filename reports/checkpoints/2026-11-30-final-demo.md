# Final demo (about 2:20 of the 9-minute talk)

**Presenter's how-to:** [docs/demo.md](../../docs/demo.md) (setup, keys, what to say, what to do if something breaks). This page keeps the design notes.

The final presentation is 9 minutes including the demo, at most 10 slides, with a hard stop. The demo takes about 2:20, leaving about 6:30 for slides. It replaces the checkpoint demo ([2026-10-21-demo.md](2026-10-21-demo.md)) in three ways: the replay is **Planner v5**, the benchmark view shows v5 on all eight tasks, and a third view puts the **real-repository results** next to the synthetic ones.

## What to open

**Primary: the standalone file** `dist/prism-demo-final.html` (128 KB, gitignored). Double-click it: it runs in any browser with no Python, no server and no network, and it carries all three views. It plays the replay at 3× and says `REPLAY ×3` in the corner.

To rebuild it (from a tree on `main`, with the result directories copied into `runs/`):

```
prism demo export --from runs/planner-v5 --task diff_review --conditions C0_recheck5,C11_planner_v5 --rep 0 --speed 3 \
  --results runs/full-cc runs/planner-v5 runs/slice runs/read runs/mask --planner C11_planner_v5 \
  --out dist/prism-demo-final.html
```

The same arguments with `prism demo replay` instead of `export` (and no `--out`) serve the page from Python, if a live server is preferred.

- **Keys:** `Space` starts. `R` resets. `1` / `2` / `3` switch views. `F11` for full screen.
- **Why rep 0:** its −43% is the median of the five recorded pairs (−55%, −47%, −43%, −29%, +34%), and the cell's pooled saving is −37%. The default pick (the median Prism cost) would have shown the best pair, −55%.
- **Why 3×:** a v5 run of this task takes 2.5–3 minutes, because the cheaper model's reads take time. At 3× the baseline finishes at 0:24 and Prism at 1:00.

## Script

Times are demo time, from the moment the page is on screen.

| Time | On screen | Say |
|---|---|---|
| 0:00–0:10 | View 1, ready screen: "Find the behavior change hidden in a 3,500 line commit" | Same task, same model, same agent. The right side goes through Prism. Played back at three times speed. **Press Space.** |
| 0:10–0:15 | Both lanes: `git diff HEAD~1 HEAD`, 26K tokens, "Claude Code saved it to a file". Right lane: Planner → **leave as is** | The agent dumps the whole diff. Claude Code already saves big outputs to a file and shows a preview, so the Planner prices its options and leaves it alone. |
| 0:15–0:35 | Both read the saved diff back (15K tokens). Right lane: Planner → **delegate to a cheaper model**; Haiku 15K → 542 tokens. Left lane reads another 11K and finishes at 0:34 | Now the agent wants the diff itself. On the left, 15K and then 11K tokens go into the context. On the right, Haiku reads them and hands back about 500 tokens each. |
| 0:35–1:00 | Right lane: second delegation (11K → 748; the wait is real), then a few small `git show` calls; finishes. "Both correct. Prism: 43% cheaper"; peak context 42K vs 85K | Same correct answer, 43% cheaper, half the peak context. It took longer: the cheap model's read is on the critical path, and that latency is a cost the Planner prices too. **Press 2.** |
| 1:00–1:35 | View 2: Planner v5 vs. stacking every module vs. the best single module, eight tasks; right, the module × harness table | Across 495 live runs: the Planner saves on all eight tasks, six significantly. Stacking every module cancels the best one on the diff task, and the best single module changes from task to task; the Planner picks per output. The same modules load in Claude Code and in Pi. **Press 3.** |
| 1:35–2:20 | View 3: the synthetic −38% above four real workloads (+3%, +11%, −1%, all n.s.) and masking +97%; right, the share of large outputs, 20% vs 0.4–3% | Then real repositories: 28 SWE-bench Verified bug fixes, finding where a fix belongs, and finding it in a real commit of up to 27,000 lines. Prism's effect is zero within the noise. The reason is on the right: on the synthetic tasks one output in five is large, on real code fewer than one in thirty; real agents grep and read a few hundred lines. And masking old history on the two longest runs doubled the cost, because every rewrite rebuilt the prompt cache. |

## Before the talk

- [ ] Laptop plugged in, sleep off, browser zoom 100%; the page is checked at 1600×900 and 1280×720
- [ ] `dist/prism-demo-final.html` open, full screen, **on the ready screen** (press `R` after a rehearsal)
- [ ] Press `2`, `3`, then `1` once before the talk, so all three views are drawn
- [ ] Rehearse with a timer: the demo slot is 2:20, the slides about 6:30

## Likely questions

- **Is 43% typical?** The five recorded pairs of this task ranged from −55% to +34%; this is the median pair. Pooled over the five, v5 is −37% on this task [−62, −10] and −38% [−46, −29] over all eight tasks.
- **Why is the real-code result zero?** The modules act on large tool outputs, and real agents rarely produce them (view 3, right). Prism's presence alone (hooks, gateway, tool list) costs +7% [−10, +31] and its decisions −3% [−16, +11] on the fix slice (F46): both indistinguishable from zero.
- **Why does masking cost so much?** Each pass rewrites old messages; Claude Code's cache breakpoints then miss everything after the system prompt, so the whole conversation is rewritten to cache at the 1-hour price, and the module re-fired on nearly every request (F48).
- **Costs on a subscription?** Every cost is API-equivalent: the gateway prices each call at API list rates.
