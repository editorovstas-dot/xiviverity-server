import json, hashlib, secrets

path = r"C:\Users\A\gather\accounts.json"
with open(path, encoding="utf-8") as f:
    data = json.load(f)

acct = None
for a in data["accounts"].values():
    if a.get("email") == "huskarmainer228@gmail.com":
        acct = a
        break

if not acct:
    print("account not found")
    raise SystemExit(1)

salt = secrets.token_hex(16)
digest = hashlib.pbkdf2_hmac("sha256", b"test123", bytes.fromhex(salt), 180000).hex()
acct["password_hash"] = "pbkdf2_sha256$180000$" + salt + "$" + digest

with open(path, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False)

# verify format
scheme, rounds, s, d = acct["password_hash"].split("$")
calc = hashlib.pbkdf2_hmac("sha256", b"test123", bytes.fromhex(s), int(rounds)).hex()
print("username:", acct["username"])
print("parts:", scheme, rounds)
print("verified:", calc == d)
