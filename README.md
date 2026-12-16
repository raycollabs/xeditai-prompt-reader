# xeditai-prompt-reader

Open Tunrai ontology, policy, and prompt-checklist reader submodule for [**xeditai-prompt**](https://github.com/raycollabs/xeditai-prompt).

This library supplies scoped, version-pinned evidence to **xeditai-prompt** so coding-agent briefs enforce domain rules, privacy boundaries, and compliance checks without leaking private packs or credentials. Its unit tests verify read-only data access, locator pinning, and retry-blueprint validation; end-to-end model benchmarks run against the standalone [xeditai/xeditai-prompt-GGUF](https://huggingface.co/xeditai/xeditai-prompt-GGUF) release artifact.

- **Plugin repository:** [github.com/raycollabs/xeditai-prompt](https://github.com/raycollabs/xeditai-prompt) (pins this repository at `vendor/xeditai-prompt-reader`, `v0.1.0` / `0bed6f4`)
- **Model weights:** [huggingface.co/xeditai/xeditai-prompt-GGUF](https://huggingface.co/xeditai/xeditai-prompt-GGUF)
- **Technical write-up:** [xeditai.com/blog/xeditai-prompt-open-weight-llm-privacy-compliance-teamwork](https://xeditai.com/blog/xeditai-prompt-open-weight-llm-privacy-compliance-teamwork)

Licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE) for attribution.
