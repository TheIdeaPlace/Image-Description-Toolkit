# Session summary, 12/18–12/19/2026: #569, provider names, 4.9.3

## What shipped

- **#571 (fixes #569):** processing a workspace that hasn't been saved opens Processing Options first, then asks where to save, so its copy choice applies to the new bundle. `_save_new_workspace_before_processing()` in `imagedescriber/imagedescriber_wx.py`; tests in `test_copy_choice_before_save_gui.py`.
- **#579 (fixes #578):** provider lists name what each provider is and bills: OpenAI (API key), OpenAI (ChatGPT plan, via Codex), Claude (API key), Claude (Claude plan, via Claude Code). One table, `PICKER_PROVIDERS` in `idt_core/providers/registry.py`; keys, settings, workspaces and `--provider` names unchanged.
- **#577:** version 4.9.3, release notes, README links. Tagged v4.9.3; the release run published signed Windows and notarized Mac assets, checksums verified.

## Decisions

- #569: ask where to save after Processing Options (chosen over saving with a default and asking later).
- #578: rename both pairs, in 4.9.3.
- Usage-limit handling for Claude Code and Codex: stop at once and say why (#580), after 4.9.3; needs the real limit output recorded first.
- Older accessibility findings from acceptance testing were filed, not fixed, for a later release.

## Testing

- CI green on every PR. GUI tests ran on CI only; windowless suite on the developer PC.
- Test VM by keyboard for #569 (frozen build, copy on and off, Escape at each prompt) and #578 (Processing Options' list).
- Acceptance tests (separate agent, JAWS and NVDA in a VM): bld01–bld03 for #569 (guide fixes between builds; bld03 passed), bld04 for #578 (names right in every list; guide wording and older faults reported).
- Both builds heard with a screen reader before merging.

## Filed

#572–#574, #576 (#575 folded into #546), #580–#586.

## Not tested

- Codex's entry in the VM's lists (the VM's Codex install failed); covered by CI tests.
- Mac `--showgui` lookup (#201) on a real Mac.
- A real Claude Code or Codex usage-limit message (#580).
