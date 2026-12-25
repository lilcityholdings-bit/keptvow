"""Ask Keptvow about a wallet before paying it. No key, no sign-up, nothing to install.

    python examples/check.py 0xSELLER_WALLET 5
"""
import json
import sys
import urllib.parse
import urllib.request

if len(sys.argv) < 2:
    sys.exit(__doc__)
query = {"pay_to": sys.argv[1], "amount_usd": sys.argv[2] if len(sys.argv) > 2 else "1"}
request = urllib.request.Request(
    "https://keptvow.com/v1/check?" + urllib.parse.urlencode(query),
    headers={"User-Agent": "keptvow-example/1.0"},
)
with urllib.request.urlopen(request, timeout=10) as answer:
    result = json.load(answer)

print("go:     ", result["go"])  # yes, small_amounts_only or no
print("max_usd:", result.get("max_usd"))  # the most to risk on one payment
print("advice: ", result["advice"])
