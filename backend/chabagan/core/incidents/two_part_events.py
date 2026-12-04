"""The two facts of R12 as two events, so the history shows them apart."""
from chabagan.core.incidents import history as h
from chabagan.core.incidents.draft import Draft
from chabagan.core.roles import Account
from chabagan.core.verification.two_part import TwoPartCheck


def record_two_part(draft: Draft, check: TwoPartCheck, account: Account) -> None:
    removal, symptom = check.removal, check.symptom
    draft.add(h.CAUSE_REMOVAL_CHECKED, account, removal.note, data={"removal": removal.record()})
    draft.add(h.SYMPTOM_CHECKED, account, check.summary,
              data={"symptom": symptom.record(), "verdict": check.verdict, "summary": check.summary,
                    "mechanism_after_fix": list(check.mechanism_after_fix)})
