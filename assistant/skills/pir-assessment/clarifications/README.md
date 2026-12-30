# Clarification ledgers

The audit trail of each interview round for real PIRs, one directory per packet:

```
clarifications/<packet stem>/<YYYYMMDDTHHMMSSZ>-L<nn>.yaml   # schemas/pir-clarification-ledger.schema.json
```

A ledger is opened from its interview with every question open, then filled in as the owner
answers: the answer, its evidence, who gave it (a person or a team, never a role word) and when,
and once the answer has been transcribed into the packet, where it landed (`applied_to`, RFC 6901
JSON pointers into the packet). A question that cannot be answered now is `deferred` to a named
owner with a revisit date, or `waived` with a reason. An answer is what the person said, "No" included;
when it is applied to a published packet's open question it carries its basis ("No: the
reconciliation at 11:05 found 0 duplicates"), because publication holds that field to the evidence
standard and a bare "No" fails it as unanswered.

```bash
python tools/open_pir_ledger.py interviews/<stem>/<ts>-I01.yaml \
  --output clarifications/<stem>/<ts>-L01.yaml
# ... record answers, apply them to pirs/<stem>.yaml ...
python tools/validate_pir_ledger.py clarifications/<stem>/<ts>-L01.yaml
python tools/validate_pir.py pirs/<stem>.yaml
```

The validator holds the ledger against both files it names: every question must be one the
interview asked (same id, rule, section and blocking flag; none missing), and every `applied_to`
pointer must name something that exists in the packet. A pointer names the field or the entry the
answer changed: a pointer to a whole section, or an answer none of whose pointers is in the
section its question was about, is a warning. A ledger is `RESOLVED` only when no question is open
and every answer has reached the packet, and the validator checks the second half by running the
packet gate on the packet: an answered question whose rule still fails there is an error, unless a
deferred or waived question on the same rule accounts for it. Answers, notes and reasons are held
to the same blame lexicon as the packet, and an answer dated before the incident began is refused.
Evidence that deliberately lives
outside this repository (a `source_artifacts` path, an `answer_source`) is prefixed `external:`
and reported rather than resolved. The packet and the interview in `scope` are never external:
the ledger is held against them, so a ledger lives in the repository that holds its packet.

`tools/check_artifact_conventions.py`, run from the root of the repository that holds the PIR,
validates every ledger under this directory.
Worked examples in all three states (open, partially resolved, resolved) are under
`examples/ledgers/good/`.
