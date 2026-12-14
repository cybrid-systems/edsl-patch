# Frozen real-repair eval v2 (#96 follow-up)

- rows: 218, sha256 `2dd4dc86b57dd2f70e26753d56e98ee62d6891b94f5b5d675ce06f608c317cca`
- parent: v1 `370838017b03bc5ea62fe92a1fd47fb6f7058daa9e5915968a32e9b1d039e010` retained unchanged
- removed for post-freeze training contamination: 2 (repair-179d1e42f7d64b coin-attempt, repair-d4bf454669e681 pad:tx-tie-text!)
- training define-key intersection: 0; internal dups: 0
- future synth rounds exclude all eval/repair/*/eval.jsonl define keys (target/context filter in scripts/synth.py)
- auxiliary check: repair rounds/DPO pairs eval overlap = 0
