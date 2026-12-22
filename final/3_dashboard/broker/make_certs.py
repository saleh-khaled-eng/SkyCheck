"""Make the TLS certificates of the broker (our own small certificate authority).

Writes  certs/ca.crt      public: every client checks the broker with it
        certs/ca.key      private, git-ignored
        certs/server.crt, certs/server.key   used by Mosquitto
        motor_node's include/ca_cert.h       the same ca.crt inside the ESP32 firmware
Run again = new CA, so restart the broker and re-flash the ESP32 after it.
"""
import datetime as dt, ipaddress, pathlib, socket
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HERE = pathlib.Path(__file__).resolve().parent
C = HERE / "certs"; C.mkdir(exist_ok=True)
now = dt.datetime.now(dt.timezone.utc)
name = lambda cn: x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SkyCheck"),
                             x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def save(stem, key, cert):
    (C / f"{stem}.key").write_bytes(key.private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    (C / f"{stem}.crt").write_bytes(cert.public_bytes(ser.Encoding.PEM))


def build(cn, issuer, pub, days):
    return (x509.CertificateBuilder().subject_name(name(cn)).issuer_name(issuer).public_key(pub)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=days)))


ca_key = ec.generate_private_key(ec.SECP256R1())
ca = (build("SkyCheck CA", name("SkyCheck CA"), ca_key.public_key(), 365)
      .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
      .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
      .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
      .sign(ca_key, hashes.SHA256()))
save("ca", ca_key, ca)

host = socket.gethostname()
key = ec.generate_private_key(ec.SECP256R1())
crt = (build(host, ca.subject, key.public_key(), 365)
       .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
       .add_extension(x509.SubjectAlternativeName([
           x509.DNSName("localhost"), x509.DNSName(host), x509.DNSName(f"{host}.local"),
           x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
       .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
       .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False)
       .sign(ca_key, hashes.SHA256()))
save("server", key, crt)

h = HERE.parents[1] / "1_sensor_node/motor_node/include/ca_cert.h"
h.write_text("// Public certificate of our CA, made by broker/make_certs.py. Not a secret.\n#pragma once\n"
             'static const char CA_CERT[] = R"PEM(\n' + (C / "ca.crt").read_text() + ')PEM";\n')
print("done:", *(p.name for p in sorted(C.iterdir())), "+ ca_cert.h")
