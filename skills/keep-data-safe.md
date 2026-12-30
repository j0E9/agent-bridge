---
name: keep-data-safe
description: Work with logins, personal data, identity papers, payments, uploads, keys or anything open to the internet.
---
**Always**
- The server decides who may see or change something, in every request. Hiding a button is no protection. Test it: ask for another person's record with your own login.
- Store passwords only as a slow salted hash (argon2, scrypt or bcrypt). Limit how often someone can try a login or a code. Sessions end, and signing out really ends them.
- Keys and passwords stay out of the code, git, logs, app files and chat. Whatever is inside an app file can be read by anyone.
- Put values into database queries as parameters. Escape text before showing it on a page. Check the type, size and name of uploads, and don't store them in a public folder.
- Use `https` everywhere outside this computer.

**Personal data and identity papers**
- Collect only what the service really needs, say why, and ask for consent. Set when it is deleted, and really delete it, copies too.
- Encrypt papers where they are stored, show only a part of the number (`XXXX XXXX 1234`), and note who opened them.
- Many countries have strict rules for this, such as India for Aadhaar numbers. Tell the user that it needs legal advice before real people use it. Use made-up papers for tests.

**Payments**
- Let a payment service handle card data; never store it. Trust only the service's signed message to the server, not the app, that something was paid. Handle the same message arriving twice.
- Count money in whole paise or cents. Keep a record of every change. Never start a real payment, refund or order yourself.

**At the end** list what is protected, what isn't yet, and what must be done before real people use it. Never call something "secure"; say what you checked.
