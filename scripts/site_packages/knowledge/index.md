# Shared authoring knowledge

[`script-design-principles.md`](script-design-principles.md) is the single,
operator-maintained source of script design preferences. Authoring and runtime
repair inject its complete text directly into their prompts. Independent acceptance
uses the same frozen version. The generator does not edit this document.

[`global-notes.md`](global-notes.md) contains reusable cross-site or broad
site-type lessons that supplement the design principles. Their maintenance requirements
are defined by the principles; tool procedure and runtime semantics belong to the
quickstart and SDK reference. Prior-round candidates, reports and
site-specific answer caches are not authoring input.

The generator edits only the working `GLOBAL_NOTES.md` at
`$AICHIVER_GLOBAL_NOTES_PATH`. The host manages its baseline, review and
persistence independently of package validation and activation.
Site-specific rules, hypotheses and evidence belong in the candidate's own notes,
not in either shared document.
See the [authoring quickstart](../../../docs/site-ai-authoring-quickstart.md).
