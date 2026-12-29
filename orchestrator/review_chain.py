"""Automatic two-reviewer PR chain with injected GitHub, review and fix adapters."""

import workflow_auto

DEEPSEEK = "deepseek"
SONNET = "sonnet"
REVIEWED_MODELS = {
    DEEPSEEK: "deepseek-v4.1-flash-1214",
    SONNET: "claude-sonnet-5-6",
}
REVIEWER_META = {
    DEEPSEEK: {"reviewer": "DeepSeek 1214", "model": REVIEWED_MODELS[DEEPSEEK],
               "signed_off": "deepseek-1214"},
    SONNET: {"reviewer": "Sonnet 5.6", "model": REVIEWED_MODELS[SONNET],
             "signed_off": "sonnet-5.6"},
}
TERMINAL = ("merged", "blocked")


def make_signature(reviewer, verdict, sha, date_pt="2026-12-27 16:30",
                   model=None, signed_off=None) -> str:
    meta = REVIEWER_META[reviewer]
    if model is None:
        model = meta["model"]
    if signed_off is None:
        signed_off = meta["signed_off"]
    return (f"Reviewer: {meta['reviewer']}\n"
            f"Model: {model}\n"
            f"Date (PT): {date_pt}\n"
            f"Verdict: {verdict}\n"
            f"Signed-off-by: {signed_off}\n"
            f"Commit reviewed: {sha}")


class ReviewChain:
    def __init__(self, gh, reviewers, fixer, max_fix_rounds=3, max_review_attempts=3,
                 max_merge_attempts=3):
        self.gh = gh
        self.reviewers = reviewers
        self.fixer = fixer
        self.max_fix_rounds = max_fix_rounds
        self.max_review_attempts = max_review_attempts
        self.max_merge_attempts = max_merge_attempts
        self.recs = {}
        self.events = []

    def _emit(self, number, event, detail=""):
        self.events.append({"number": number, "event": event, "detail": detail})

    def on_ready_for_qa(self, number, title="", head_sha=None):
        number = int(number)
        if head_sha is None:
            head_sha = self.gh.get_pr(number)["headRefOid"]
        rec = self.recs[number] = {
            "number": number, "title": title, "head_sha": head_sha,
            "stage": "deepseek_review", "status": "running", "merge_attempts": 0,
            "sigs": {}, "signed": {}, "blocked_reason": None, "merged_sha": None,
            "fix_rounds": dict.fromkeys(REVIEWED_MODELS, 0),
            "review_attempts": dict.fromkeys(REVIEWED_MODELS, 0),
            "notes": dict.fromkeys(REVIEWED_MODELS, ""),
        }
        self._emit(number, "ready_for_qa", head_sha)
        return rec

    def _block(self, rec, reason):
        rec.update(stage="blocked", status="blocked", blocked_reason=reason)
        self._emit(rec["number"], "blocked", reason)

    def _sig_ok(self, reviewer, number, sha):
        parsed = workflow_auto.parse_signature(self.recs[number]["sigs"].get(reviewer, ""))
        return (workflow_auto.review_passed(parsed, sha)
                and parsed.get("commit") == sha
                and parsed.get("model") == REVIEWED_MODELS[reviewer])

    def _schedule_fix(self, rec, reviewer, notes):
        rec["notes"][reviewer] = notes
        if rec["fix_rounds"][reviewer] >= self.max_fix_rounds:
            self._block(rec, f"{reviewer} fix rounds cap")
            return
        rec["fix_rounds"][reviewer] += 1
        rec["stage"] = f"{reviewer}_fix"

    def _review(self, rec, reviewer):
        number, sha = rec["number"], rec["head_sha"]
        attempts = rec["review_attempts"]
        if attempts[reviewer] >= self.max_review_attempts:
            self._block(rec, f"{reviewer} review attempts cap")
            return rec["stage"]
        attempts[reviewer] += 1
        result = self.reviewers.review(reviewer, number, sha)
        if result.get("sha") != sha:
            self._emit(number, f"{reviewer}_stale_review", result.get("sha"))
            return "stale"

        detail = result.get("detail") or ""
        if result.get("verdict") == "PASS":
            rec["sigs"][reviewer] = make_signature(reviewer, "PASS", sha)
            rec["signed"][reviewer] = sha
            self._emit(number, f"{reviewer}_pass", sha)
            if reviewer == DEEPSEEK:
                rec["stage"] = "sonnet_review"
            elif self._sig_ok(DEEPSEEK, number, sha):
                rec["stage"] = "merge"
            else:
                rec["stage"] = "deepseek_review"
                self._emit(number, "deepseek_pass_required", sha)
        elif result.get("verdict") == "FAIL":
            rec["sigs"].pop(reviewer, None)
            rec["signed"].pop(reviewer, None)
            self._emit(number, f"{reviewer}_fail", detail)
            self._schedule_fix(rec, reviewer, detail)
        else:
            self._emit(number, f"{reviewer}_review_error", detail)
        return rec["stage"]

    def _fix(self, rec, reviewer):
        number, sha = rec["number"], rec["head_sha"]
        result = self.fixer.fix(reviewer, number, sha, rec["notes"][reviewer])
        new_sha = result.get("new_sha")
        if result.get("pushed") and new_sha and new_sha != sha:
            self._emit(number, f"{reviewer}_fix_pushed", new_sha)
            self._restart_reviews(rec, new_sha)
        else:
            self._emit(number, f"{reviewer}_fix_error", result.get("error", ""))
            self._schedule_fix(rec, reviewer, rec["notes"][reviewer])

    def _restart_reviews(self, rec, sha):
        rec.update(head_sha=sha, sigs={}, signed={}, stage="deepseek_review",
                   review_attempts=dict.fromkeys(REVIEWED_MODELS, 0), merge_attempts=0)
        self._emit(rec["number"], "reenter_deepseek", sha)

    def _merge_gate(self, number, rec, pr):
        if pr["state"] != "OPEN" or pr["merged"] or pr["isDraft"]:
            return "not open"
        if pr["headRefOid"] != rec["head_sha"]:
            return "head sha mismatch"
        if pr["conflict"]:
            return "merge conflict"
        for reviewer in (DEEPSEEK, SONNET):
            if not self._sig_ok(reviewer, number, rec["head_sha"]):
                name = REVIEWER_META[reviewer]["reviewer"].lower()
                return f"no {name} pass on head sha"
        return None

    def _merge(self, rec):
        number = rec["number"]
        pr = self.gh.get_pr(number)
        reason = self._merge_gate(number, rec, pr)
        if reason is None:
            if rec["merge_attempts"] >= self.max_merge_attempts:
                self._block(rec, "merge attempts cap")
                return
            rec["merge_attempts"] += 1
            result = self.gh.merge(number, rec["head_sha"])
            if result["merged"]:
                rec.update(stage="merged", status="merged", merged_sha=result["merge_sha"])
                self._emit(number, "merged", rec["merged_sha"])
                return
            error = result.get("error") or ""
            if "conflict" not in error.lower():
                self._emit(number, "merge_error", error)
                if rec["merge_attempts"] >= self.max_merge_attempts:
                    self._block(rec, "merge attempts cap")
                return
            reason = "merge conflict"

        self._emit(number, "merge_sent_back", reason)
        if reason == "merge conflict":
            self._schedule_fix(rec, DEEPSEEK, reason)
        elif reason == "head sha mismatch" and pr["headRefOid"]:
            self._restart_reviews(rec, pr["headRefOid"])
        elif reason.startswith("no "):
            rec.update(sigs={}, signed={}, stage="deepseek_review")
        else:
            self._block(rec, reason)

    def step(self, number):
        rec = self.recs[int(number)]
        stage = rec["stage"]
        if stage in ("deepseek_review", "sonnet_review"):
            return self._review(rec, stage.split("_")[0])
        if stage in ("deepseek_fix", "sonnet_fix"):
            self._fix(rec, stage.split("_")[0])
        elif stage == "merge":
            self._merge(rec)
        elif stage not in TERMINAL:
            self._block(rec, f"unknown stage {stage}")
        return rec["stage"]

    def drive(self, number, max_steps=60):
        rec = self.recs[int(number)]
        for _ in range(max_steps):
            if rec["stage"] in TERMINAL:
                break
            self.step(number)
        return rec

    def tick(self, numbers):
        return {int(number): self.step(number) for number in numbers}
