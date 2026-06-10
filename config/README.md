# Configuration Notes

## AI Prompt Caching

The AI prompt templates in `ai_prompts.yml` are organized to make provider-side
prefix caching more likely to work. `default.yml` keeps only runtime behavior
such as provider settings, task thinking flags, and `ai.prompts_path`.

- keep the shared system prefix stable;
- keep task instructions and output schemas stable;
- place variable input data in the final user message;
- serialize variable payloads consistently as sorted JSON.

These are project design conventions, not provider API parameters. Do not add
cache strategy notes to runtime YAML unless the value is actually consumed by
code.

When AI calls are implemented, usage logging should capture provider cache
metrics when available, such as DeepSeek's `prompt_cache_hit_tokens` and
`prompt_cache_miss_tokens`.
