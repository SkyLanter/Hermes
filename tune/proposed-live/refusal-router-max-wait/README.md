# refusal-router all-limited max wait patch (reviewer note 8)

Patch file: refusal-router-all-limited-max-wait.patch (apply to the refusal-router plugin folder, not live here).
Config key: all_limited_max_wait_s (default 1800 seconds, 0 = wait forever as before).
When all chain providers stay limited past the cap the router logs GIVE-UP and raises RuntimeError so the
Hermes turn fails cleanly instead of sleeping in _nap forever. Not applied to the live plugin by this job.

Test: copy refusal-router/__init__.py with the patch applied next to test_max_wait.py and run: python test_max_wait.py
Result in job evidence/router_max_wait_test.txt: ok true (max_wait_2s raised after 3s, 2 naps, GIVE-UP logged; 0 = old path).
