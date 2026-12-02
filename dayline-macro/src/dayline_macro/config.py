"""Explicit configuration loading. Secrets are loaded only for DS requests."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .core import MacroError


@dataclass(frozen=True)
class Settings:
    project: Path
    data: Path
    tdx: Path
    budget: dict
    deepseek: dict
    codex: dict
    retention: dict

    @classmethod
    def load(cls, project, data=None):
        project = Path(project).resolve()
        try:
            raw = tomllib.loads((project / 'config/settings.toml').read_text('utf-8-sig'))
            budget = raw['budget']
            limits = {'max_http_attempts_per_run': (1, 200), 'max_http_attempts_per_scope': (1, 30),
                      'max_paid_attempts_per_month': (1, 100000), 'max_chat_calls_per_run': (1, 10),
                      'max_retries': (0, 2), 'timeout_seconds': (1, 90),
                      'run_timeout_seconds': (30, 1800), 'source_cache_hours': (0, 168),
                      'max_documents_per_packet': (1, 20), 'max_chars_per_document': (100, 20000)}
            for key, (low, high) in limits.items():
                if type(budget[key]) is not int or not low <= budget[key] <= high:
                    raise ValueError(key)
            ds, codex = raw['deepseek'], raw['codex']
            if type(ds['enabled']) is not bool or not 256 <= ds['max_output_tokens'] <= 16384:
                raise ValueError('deepseek')
            parts = urlsplit(ds['base_url'])
            if parts.scheme != 'https' or parts.hostname != 'api.deepseek.com' or parts.username or parts.password:
                raise ValueError('官方 DS 端点')
            if parts.path not in {'', '/', '/v1', '/v1/'} or parts.query or parts.fragment or parts.port not in {None, 443}:
                raise ValueError('DS 基址')
            if codex['model'] not in {'gpt-6.1-sol', 'gpt-6-astra', 'gpt-6-luna'}:
                raise ValueError('codex model')
            if codex['reasoning_effort'] not in {'low', 'medium', 'high', 'xhigh'}:
                raise ValueError('reasoning effort')
            if not 30 <= codex['timeout_seconds'] <= 900 or not 1 <= codex['max_runs_per_month'] <= 1000:
                raise ValueError('codex budget')
            if not 1 <= raw['retention']['ordinary_body_days'] <= 365:
                raise ValueError('retention')
            data_path = Path(data).resolve() if data else (project / raw['data_directory']).resolve()
            # Never accidentally open or migrate the adjacent technical database.
            if data_path.name.casefold() in {'desktop', 'dayline-research'} or any(part.casefold() == 'dayline-research' for part in data_path.parts):
                raise ValueError('宏观数据目录不能指向技术工程')
            return cls(project, data_path, (project / raw['tdx_directory']).resolve(), budget, ds, codex, raw['retention'])
        except (KeyError, ValueError, TypeError, OSError) as exc:
            raise MacroError(f'配置无效或无法读取（{type(exc).__name__}）；请检查 config/settings.toml。') from None

    def credentials(self):
        if not self.deepseek['enabled']:
            raise MacroError('DS 尚未启用；先在 config/settings.toml 设置 enabled=true 并配置密钥。')
        key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
        model = os.environ.get('DEEPSEEK_MODEL', self.deepseek['model']).strip()
        if not key:
            path = (self.project / self.deepseek['credentials_file']).resolve()
            try:
                local = tomllib.loads(path.read_text('utf-8-sig'))
                key = str(local.get('api_key', '')).strip()
            except (OSError, ValueError):
                raise MacroError('无法读取 DS 私密配置；请使用环境变量或 config/deepseek.local.toml。') from None
        if not key or not model or '\n' in key or '\r' in key:
            raise MacroError('DS 密钥或模型未配置。')
        return Credentials(key, model)


@dataclass(frozen=True)
class Credentials:
    api_key: str = field(repr=False)
    model: str
