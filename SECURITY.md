# Bring your own key

This build ships **no API key**. You supply your own SubQ key locally.

```bash
cp .env.example .env
# edit .env and set SUBQ_API_KEY=...
chmod 600 .env
```

`.env` is git-ignored and read only by the server process. The key is never
logged, stored in the database, or included in any API response.

## Please delete the key when you are done

If you paste a key into the browser's "Bring your own key" drawer, it is kept in
memory for that page only and sent with the generation request — it is not
written to disk by this app. Even so:

**Enter a key you are willing to lose, and delete it in your SubQ console when
you finish.** This is a demo build, not an audited secret manager. I cannot
guarantee the safety of a key you type into a web page, and you should not use a
long-lived production credential with it.

## Recommended practice

- Create a short-lived, low-quota key specifically for trying this demo.
- Revoke it in the console afterwards.
- Never commit a real `.env` or paste a key into an issue, a chat, or a screenshot.
