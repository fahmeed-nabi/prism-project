# How to give the Prism demo

The demo is slide 6 of the final presentation. It runs for about **2 minutes 20 seconds**, from 3:05 to 5:25 of the 9-minute talk. Then you go back to the slides at slide 7.

Slides: [Prism: final presentation](https://claude.ai/artifact/WzJVqSFQFcfkQRN9ThpXEd). Each slide's speaker notes give its time window.

## What you need

- **The demo file**, `dist/prism-demo-final.html` (about 128 KB). It is one self-contained web page. It needs no Python, no server and no internet connection, so a bad room network can't break it.
- **Any modern browser.** Edge or Chrome on Windows matches what we tested. On a Mac the page works, but it uses fallback fonts, because its fonts ship with Windows.
- **A screen of 1280×720 or larger.** The page is checked at 1600×900 and 1280×720.

## Before the talk

1. Plug in the laptop and turn sleep off.
2. Set the browser zoom to 100%.
3. Open `dist/prism-demo-final.html` by double-clicking it.
4. Press `2`, then `3`, then `1`, so every view has drawn once.
5. Press `F11` for full screen.
6. Leave it on the **ready screen**, which shows the task and a "Start the runs" button. If you rehearsed, press `R` to reset.
7. Have the slides open in another window, on slide 6.

## Controls

| Key | Does |
|---|---|
| `Space` | Starts the replay (view 1) |
| `R` | Resets the replay to the ready screen |
| `1` | View 1: one task, with and without Prism |
| `2` | View 2: all runs on the synthetic benchmark |
| `3` | View 3: the same comparison on real repositories |
| `F11` | Full screen on and off |

The replay is a **recorded** run, played at **3× speed**. The page says `REPLAY ×3` in the corner, so say so out loud too: nothing is hidden.

## What to do and say

Times count from the moment you switch to the browser.

| Time | Do | On screen | Say |
|---|---|---|---|
| 0:00 | Switch to the browser | View 1, ready screen: "Find the behavior change hidden in a 3,500 line commit" | "Same task, same model, same agent. The right side goes through Prism. This is a recorded run at three times speed." |
| 0:10 | Press **Space** | Both lanes run `git diff HEAD~1 HEAD`: 26K tokens, "Claude Code saved it to a file". Right lane: Planner → **leave as is** | "The agent dumps the whole diff. Claude Code already saves big outputs to a file, so the Planner prices its options and leaves it alone." |
| 0:15 | Watch | Both lanes read the saved diff back, 15K tokens. Right lane: Planner → **delegate to a cheaper model**, and Haiku turns 15K into 542 tokens. Left lane reads another 11K and finishes at about 0:34 | "Now the agent wants the diff itself. On the left, 15K and then 11K tokens go into the context. On the right, a cheaper model reads them and hands back about 500 tokens each." |
| 0:35 | Keep talking through the wait | Right lane: a second delegation (11K → 748 tokens). The wait is real: the cheap model is reading. Then a few small commands, and it finishes at about 1:00 with "Both correct. Prism: 43% cheaper" | "Same correct answer, 43% cheaper, and half the peak context. It took longer, because the cheap model's read is on the critical path. The Planner prices that latency too." |
| 1:00 | Press **2** | View 2: for each of 8 tasks, Planner v5 against stacking every module and against the best single module. Right: which modules run in which harness | "Across 495 live runs, the Planner saves on all eight tasks, six of them significantly. Stacking every module cancels the best one on the diff task, and the best single module changes from task to task. The Planner picks per output. The same modules load in Claude Code and in Pi." |
| 1:35 | Press **3** | View 3: synthetic −38% above four real workloads (+3%, +11%, −1%, all not significant) and masking +97%. Right: share of large tool outputs, 20% against 0.4–3% | "Then real repositories: 28 SWE-bench Verified bug fixes, finding where a fix belongs, and finding it in a real commit of up to 27,000 lines. Prism's effect is zero within the noise. The reason is on the right: on the synthetic tasks one output in five is large, on real code fewer than one in thirty. And masking old history on the two longest runs doubled the cost, because every rewrite rebuilt the prompt cache." |
| 2:20 | Switch back to the slides | Slide 7 | |

If you are running short on time, skip the narration during the 0:35 wait, and spend less time on view 2. Don't skip view 3: it carries the main result.

## If something goes wrong

| Problem | Fix |
|---|---|
| The replay already played, or you pressed Space too early | Press `R`, then `Space` |
| View 2 or 3 is blank | Press `1`, then the view's number again |
| The page looks cramped | Set the zoom to 100% (`Ctrl+0`) and use full screen (`F11`) |
| The file won't open | Use the laptop's other browser. The page has no external dependencies |
| Nothing works | Skip to slide 7 and say the numbers from view 3: synthetic −38%, real fixes +3%, locate +11%, review −1%, masking +97% |

## Likely questions

- **Is 43% typical?** The five recorded pairs for this task ranged from −55% to +34%. This is the median pair. Pooled over all five, Planner v5 saves 37% on this task, and 38% over all eight tasks.
- **Why is the real-code result zero?** The modules act on large tool outputs, and real agents rarely produce them. Prism's presence alone (its hooks, gateway and tool) measured +7% on the fix slice, and its decisions −3%. Both are within the noise.
- **Why does masking cost so much?** Each pass rewrites old messages. Claude Code's prompt cache then misses everything after the system prompt, so the whole conversation is written to cache again at the 1-hour price. Masking also fired again on nearly every request.
- **Are these costs real dollars?** They are API-equivalent. The runs used a subscription, and the gateway prices every call at API list rates.
- **Why is it a recording?** A live run takes 2.5 to 3 minutes and varies from run to run, and the room's network is unknown.

## Rebuilding the demo file

You only need this if the results change. Run it from a checkout of `main` with the result directories in `runs/`:

```
prism demo export --from runs/planner-v5 --task diff_review --conditions C0_recheck5,C11_planner_v5 --rep 0 --speed 3 --results runs/full-cc runs/planner-v5 runs/slice runs/read runs/mask --planner C11_planner_v5 --out dist/prism-demo-final.html
```

To serve the same demo from Python instead of the file, use `prism demo replay` with the same arguments, minus `--out`. It opens the page at `http://127.0.0.1:8800/`.

The design notes behind this demo, including why we replay rep 0, are in [reports/checkpoints/2026-11-30-final-demo.md](../reports/checkpoints/2026-11-30-final-demo.md).
