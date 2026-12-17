# system-map quiz (10 questions)

Answer briefly from the system-map skill only. No tools needed.
Fresh-session proof: `hermes -p hermes-tune -z "<10 questions>" -s system-map --usage-file <job>\evidence\quiz-usage.json`.
Grader: `quiz-grade.md` in the job evidence folder. Pass = 9/10 or better.

| # | Question | Expected answer |
|---|---|---|
| 1 | Which machine is the brain, and at what RAM level does it stop taking new jobs? | NUC; under 80% RAM (takes jobs while RAM < 80%; overflow at/over 80%). |
| 2 | When the NUC is full, where do hard jobs and easy jobs go, and at what RAM gate do the laptops take jobs? | Hard -> Scar, easy -> Acer; each while RAM < 85%; if one is full/offline use the other; all full -> queue. |
| 3 | Name the 3 app agents and which machine each runs on. | Retarded Hermes (NUC), Scar, Acer. |
| 4 | Which profile runs queue jobs first, and what does Retarded Hermes do? | hermes-slave runs queue jobs first; Retarded Hermes only directs/chats. |
| 5 | Which model is used, and in what order are providers tried? | DeepSeek V4.1 Flash 1214 only; OpenKodo first, then OpenCode Go / GOAT (Command Code) split. |
| 6 | What is the OpenCode Go / GOAT split now and when/where does it change? | 30/70 (ratio_goat 0.7) until Sun Dec 20 2026 4 PM PT, then 50/50 session-hash split. |
| 7 | What happens when all chain providers are limited, and is Hermes's own active model used as fallback? | The call queues and retries the chain every 120 s; no, it never falls back to Hermes's own active model. |
| 8 | Which model do vision/image checks use? | The same DeepSeek V4.1 Flash 1214 (OpenKodo first, same order). |
| 9 | Name the live queue path and the test queue path. | Live C:\AI\shared\jobs\queue; test C:\AI\shared\jobs-tune\queue (test jobs in C:\AI\shared\jobs-tune\jobs-local). |
| 10 | What does a job need to pass review (score and loops), and what file marks it finished? | Real self-score 9/10 or better after at least 5 self-review loops; done.json (schema hermes-done/1) marks it finished. |
