"""연습을 시작하는 쪽이 쓰는 준비: 연습용 인증서와 가짜 증권사의 설정. 가짜 서버는 이 모듈을 쓰지 않는다.

@doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
"""

import os
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from roboframework.broker.kis_live import LIVE_ORDER_CALLS, KisLiveBroker

NAMES = ("openapi.koreainvestment.com", "api.telegram.org")


def make_certificates(folder: Path, names: Sequence[str] = NAMES, *, around: datetime | None = None) -> dict[str, Path]:
    """연습용 발급 기관과 서버 인증서를 새로 만든다. 발급 기관의 개인 키는 파일로 남기지 않는다.

    연습은 시계를 지난 날로 옮기므로 around(기본은 지금)의 앞뒤 한 해 동안 맞는다.
    돌려주는 것은 authority(믿을 파일), certificate, key, empty(SSL_CERT_DIR에 줄 빈 폴더)의 자리다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    around = around or datetime.now().astimezone()
    start, end = around - timedelta(days=365), around + timedelta(days=365)
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "RoboFramework practice only")])
    issuer_key, server_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())

    def build(subject: x509.Name, key: ec.EllipticCurvePrivateKey, *, is_authority: bool) -> x509.CertificateBuilder:
        usage = dict.fromkeys(
            ("content_commitment", "key_encipherment", "data_encipherment", "key_agreement", "encipher_only", "decipher_only"),
            False,
        )
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start)
            .not_valid_after(end)
            .add_extension(x509.BasicConstraints(ca=is_authority, path_length=0 if is_authority else None), critical=True)
            .add_extension(
                x509.KeyUsage(digital_signature=not is_authority, key_cert_sign=is_authority, crl_sign=is_authority, **usage),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
        )

    authority = build(issuer, issuer_key, is_authority=True).sign(issuer_key, hashes.SHA256())
    server = (
        build(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]), server_key, is_authority=False)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name) for name in names]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(issuer_key, hashes.SHA256())
    )
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    places = {
        "authority": folder / "practice-authority.pem",
        "certificate": folder / "practice-server.pem",
        "key": folder / "practice-server.key",
        "empty": folder / "no-certificates",
    }
    places["authority"].write_bytes(authority.public_bytes(serialization.Encoding.PEM))
    places["certificate"].write_bytes(server.public_bytes(serialization.Encoding.PEM))
    private = server_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with os.fdopen(os.open(places["key"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(private)
    places["empty"].mkdir()
    return places


def order_codes() -> dict[str, str]:
    """가짜 증권사의 설정 order_codes. 실전 주문의 거래 코드는 저장소에서 broker/kis_live.py에만 적는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    codes = KisLiveBroker._order_codes
    made = {"buy": codes.buy, "sell": codes.sell, "cancel": codes.cancel}
    assert set(made.values()) == {tr_id for _, tr_id, _ in LIVE_ORDER_CALLS}
    return made
