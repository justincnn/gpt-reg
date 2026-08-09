"""
moemail email provider for ChatGPT registration tool.

moemail (https://github.com/beilunyang/moemail) 临时邮箱 API.
域名从上游 /api/config 获取并随机选择(不固定一个).

API:
  GET  /api/config                   获取系统配置(含域名列表)
  POST /api/emails/generate          生成临时邮箱
  GET  /api/emails/{emailId}         获取邮件列表
  GET  /api/emails/{emailId}/{messageId}  获取单封邮件
"""

import random
import re
import time
import logging
from typing import Optional, Dict, Any, List

import requests

from .common import EmailProvider, EmailProviderError, EmailTimeoutError

logger = logging.getLogger(__name__)


class MoEmailProvider(EmailProvider):
    """moemail-based temporary email provider."""

    def __init__(self, config: Dict[str, Any] = None):
        super().__init__(config)
        cfg: Dict[str, Any] = config or {}
        self.api_base = str(cfg.get('api_base', 'https://zml.newbiz.eu.org')).rstrip('/')
        self.api_key = str(cfg.get('api_key', '')).strip()
        self.fixed_domain = str(cfg.get('domain', '')).strip() or None
        self.session = requests.Session()
        self._domains: List[str] | None = None
        self._email_ids: Dict[str, str] = {}

    # ------------------------------------------------------------------
    def _headers(self) -> Dict[str, str]:
        return {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json",
        }

    def _get_domain(self) -> str:
        """返回邮箱域名: 配置值优先, 否则从上游 /api/config 获取多次随机."""
        if self.fixed_domain:
            return self.fixed_domain
        if self._domains is None:
            resp = self.session.get(f"{self.api_base}/api/config", headers=self._headers(), timeout=15)
            resp.raise_for_status()
            data = resp.json()
            raw = (
                data.get("emailDomains")
                or data.get("domains")
                or (data.get("data") or {}).get("emailDomains")
                or (data.get("data") or {}).get("domains")
                or ""
            )
            if isinstance(raw, str):
                domains = [d.strip() for d in raw.split(",") if d.strip()]
            elif isinstance(raw, list):
                domains = [d for d in raw if isinstance(d, str) and d.strip()]
            else:
                domains = []
            if not domains:
                raise EmailProviderError(f"moemail /api/config 未返回域名列表: {data}")
            self._domains = domains
            logger.info("moemail domains: %d 个", len(domains))
        return random.choice(self._domains)

    # ------------------------------------------------------------------
    def create_email(self) -> str:
        """Create a new temporary email address."""
        try:
            domain = self._get_domain()
            name = "gpt" + str(int(time.time()))[-8:]
            payload = {
                "name": name,
                "expiryTime": 3600000,  # 1 小时
                "domain": domain,
            }
            resp = self.session.post(
                f"{self.api_base}/api/emails/generate",
                json=payload,
                headers=self._headers(),
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
            payload_data = data.get("data") or data
            email_id = (
                payload_data.get("id")
                or payload_data.get("emailId")
                or payload_data.get("_id")
            )
            address = payload_data.get("address") or payload_data.get("email")
            if not email_id or not address:
                raise EmailProviderError(f"moemail 创建邮箱失败: {data}")
            self._current_email = address
            self._current_token = str(email_id)
            self._email_ids[address] = str(email_id)
            return address
        except requests.HTTPError as e:
            raise EmailProviderError(f"moemail create_email HTTP {e.response.status_code}") from e
        except Exception as e:
            raise EmailProviderError(f"moemail create_email: {e}") from e

    # ------------------------------------------------------------------
    def _get_messages(self, email: str) -> List[Dict[str, Any]]:
        """Fetch message list for an email."""
        email_id = self._email_ids.get(email)
        if not email_id:
            return []
        resp = self.session.get(
            f"{self.api_base}/api/emails/{email_id}",
            headers=self._headers(),
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("messages") or (data.get("data") or {}).get("messages") or []

    def _get_message_body(self, email: str, message_id: str) -> str:
        email_id = self._email_ids.get(email)
        if not email_id:
            return ""
        resp = self.session.get(
            f"{self.api_base}/api/emails/{email_id}/{message_id}",
            headers=self._headers(),
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        return (
            str(data.get("text") or "")
            or str(data.get("html") or "")
            or str(data.get("raw") or "")
            or str(data)
        )

    # ------------------------------------------------------------------
    def wait_for_code(self, email: str, timeout: int = 120) -> Optional[str]:
        """Wait for and return a 6-digit verification code."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                messages = self._get_messages(email)
                for msg in messages:
                    message_id = (
                        msg.get("id")
                        or msg.get("messageId")
                        or msg.get("_id")
                    )
                    if not message_id:
                        continue
                    body = self._get_message_body(email, message_id)
                    code = self._extract_code(body)
                    if code:
                        return code
            except Exception as e:
                logger.debug("moemail poll: %s", e)
            time.sleep(2)
        return None

    @staticmethod
    def _extract_code(body: str) -> Optional[str]:
        """Extract X-digit verification code from email body."""
        if not body:
            return None
        clean = re.sub(r"=\r?\n", "", body)
        # 常见格式: "your verification code is 123456" / "code: 123456"
        m = re.search(r"(?<![\d])(\d{6})(?![\d])", clean)
        if m:
            return m.group(1)
        return None

    # ------------------------------------------------------------------
    def get_inbox(self, email: str) -> list:
        """Get inbox messages for debugging."""
        try:
            return self._get_messages(email)
        except Exception:
            return []