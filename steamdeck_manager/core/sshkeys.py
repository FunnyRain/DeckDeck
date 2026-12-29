"""SSH-ключи в один клик: генерация Ed25519 и установка ключа на Steam Deck.

* :func:`generate_ed25519_keypair` — создать пару ключей (OpenSSH private +
  ``.pub``) локально (через ``cryptography``);
* :func:`deploy_public_key` — добавить публичный ключ в
  ``~/.ssh/authorized_keys`` на Deck (идемпотентно, с правильными правами).
"""

from __future__ import annotations

import os
import shlex

from .ssh_client import CommandResult, DeckSSHError, DeckSSH

__all__ = [
    "generate_ed25519_keypair",
    "deploy_public_key",
    "build_deploy_public_key_command",
]


def generate_ed25519_keypair(
    private_path: str,
    comment: str = "deckdeck@windows",
    overwrite: bool = False,
) -> tuple[str, str]:
    """Сгенерировать Ed25519-ключ в формате OpenSSH.

    Приватный ключ (PEM ``OPENSSH PRIVATE KEY``, без шифрования) пишется в
    ``private_path``, публичный — в ``private_path + ".pub"``. На POSIX каталог
    ключа (если он создаётся) получает права 700, приватный файл — 600.

    Args:
        private_path: путь к приватному ключу.
        comment: комментарий в публичной строке (например, ``deckdeck@windows``).
        overwrite: перезаписывать ли существующие файлы.

    Returns:
        ``(private_path, public_line)``, где ``public_line`` —
        ``"ssh-ed25519 AAAA... <comment>"``.

    Raises:
        FileExistsError: файл ключа (или ``.pub``) уже существует, а
            ``overwrite=False``.
        DeckSSHError: нет пакета ``cryptography`` или не удалось создать каталог.
    """
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except Exception as exc:  # pragma: no cover - зависит от окружения
        raise DeckSSHError(
            "Для генерации SSH-ключей необходим пакет cryptography"
        ) from exc

    path = os.path.abspath(os.path.expanduser(os.fspath(private_path)))
    pub_path = path + ".pub"

    if not overwrite:
        for existing in (path, pub_path):
            if os.path.exists(existing):
                raise FileExistsError(
                    f"Файл ключа уже существует: {existing}. "
                    "Укажите другое имя или разрешите перезапись."
                )

    key = Ed25519PrivateKey.generate()
    private_bytes = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = key.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    )
    public_b64 = public_bytes.decode("ascii").strip()
    comment_clean = str(comment or "").strip().replace("\r", " ").replace("\n", " ")
    public_line = f"{public_b64} {comment_clean}".strip() if comment_clean else public_b64

    parent = os.path.dirname(path)
    if parent:
        try:
            existed = os.path.isdir(parent)
            os.makedirs(parent, exist_ok=True)
            if not existed and os.name == "posix":
                os.chmod(parent, 0o700)
        except OSError as exc:
            raise DeckSSHError(
                f"Не удалось создать каталог для ключа «{parent}»: {exc}"
            ) from exc

    created: list[str] = []
    try:
        with open(path, "wb") as fh:
            fh.write(private_bytes)
        created.append(path)
        if os.name == "posix":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        with open(pub_path, "wb") as fh:
            fh.write((public_line + "\n").encode("utf-8"))
        created.append(pub_path)
        if os.name == "posix":
            try:
                os.chmod(pub_path, 0o644)
            except OSError:
                pass
    except Exception:
        for created_path in created:
            try:
                os.remove(created_path)
            except OSError:
                pass
        raise

    return path, public_line


def build_deploy_public_key_command(public_line: str) -> str:
    """Собрать команду добавления публичного ключа в ``~/.ssh/authorized_keys``.

    Команда идемпотентна (``grep -qxF`` не даёт дублировать ключ), создаёт
    ``~/.ssh`` с правами 700 и ``authorized_keys`` с правами 600; ключ
    экранируется через ``shlex.quote``.

    Raises:
        DeckSSHError: пустая/многострочная строка или строка не похожа на ключ.
    """
    line = str(public_line or "").strip()
    if not line:
        raise DeckSSHError("Пустая строка публичного ключа")
    if "\n" in line or "\r" in line:
        raise DeckSSHError("Публичный ключ должен быть одной строкой")
    parts = line.split()
    if len(parts) < 2 or not parts[0].startswith(("ssh-", "ecdsa-", "sk-")):
        raise DeckSSHError(
            "Строка не похожа на публичный SSH-ключ "
            "(ожидается «тип ключа base64 [комментарий]»)"
        )
    quoted = shlex.quote(line)
    return (
        "mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
        "touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && "
        f"(grep -qxF -- {quoted} ~/.ssh/authorized_keys || "
        f"printf '%s\\n' {quoted} >> ~/.ssh/authorized_keys)"
    )


def deploy_public_key(ssh: DeckSSH, public_line: str) -> CommandResult:
    """Добавить публичный ключ в ``~/.ssh/authorized_keys`` на Deck.

    Returns:
        :class:`CommandResult` выполнения команды (код возврата и stderr как есть).

    Raises:
        DeckSSHError: некорректная строка ключа (до выполнения команды).
        DeckSSHError / DeckConnectionError: ошибка выполнения команды.
    """
    command = build_deploy_public_key_command(public_line)
    return ssh.exec(command, timeout=20.0)
