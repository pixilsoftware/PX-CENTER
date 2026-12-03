# Contributing to PX-CENTER

Thank you for helping. Bug reports, ideas and code are all welcome. Everyone taking part follows the
[Code of Conduct](CODE_OF_CONDUCT.md).

## Reporting a problem

[Open an issue](https://github.com/pixilsoftware/PX-CENTER/issues/new) with your Fedora version, the PX-CENTER
version (Settings → This version) and what you saw. Issues are public: do not paste anything personal, and never
attach a problem report from **Diagnostics & Logs → Save Problem Report** to an issue, as its pictures show what was
on your screen. If it is needed, we will ask, and you decide whether to share it privately.

Security problems go privately, as [SECURITY](SECURITY.md) explains, not in a public issue.

## Contributing code

1. Fork the repository and make your change on a branch.
2. Run the tests: `python3 -B -m unittest discover -s tests`. Add tests for what you change.
3. Keep the app's rules: reading never needs a password; nothing changes the computer unless the person asks, after
   a window that shows exactly what will change; nothing is sent anywhere unless the person asks.
4. Never put real people's names, computer names, network names or addresses in code, tests or commit messages. Use
   made-up samples.
5. Open a pull request that says what changed and why.

## Licence and sign-off (DCO)

PX-CENTER is MIT licensed. By contributing, you agree that your contribution is licensed under the same
[MIT License](LICENSE), and you confirm the [Developer Certificate of Origin 1.1](https://developercertificate.org):
that you wrote it, or otherwise have the right to submit it under that licence.

Confirm this by signing off every commit:

```bash
git commit -s -m "Describe the change"
```

This adds a line `Signed-off-by: Your Name <your@email>` to the commit. Pull requests whose commits are not signed
off cannot be merged.

Do not contribute code, icons, images or text copied from projects whose licence does not allow it, or that you are
not allowed to share.
