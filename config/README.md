# Configuration Notes

## AI Provider Credentials

AI support is enabled by default, but provider calls only run when a DeepSeek
API key is available. Without a key, AI-backed steps return a clear
`missing_api_key` status and deterministic fallback code can continue.

Set this in `config/local.yml`:

```yaml
ai:
  enabled: true
  api_key: your-deepseek-api-key
```

Alternatively, leave `api_key` out of `config/local.yml` and export
`DEEPSEEK_API_KEY` in the shell before starting notebooks, probes, or the WebUI.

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

AI response metadata captures provider usage fields when available, such as
DeepSeek's `prompt_cache_hit_tokens` and `prompt_cache_miss_tokens`.
