---
name: test-for-real
description: Before calling a feature, app or website finished, to test it the way real people use it.
---
Passing unit tests don't show that people can use it. Use the finished thing itself.

1. List the main tasks of a user, for example "sign up, book, pay, cancel". Do each one from start to end in the real app, on an emulator, in a browser or with real requests, not only through the code.
2. Then try what goes wrong in real life:
   - empty, very long, wrong and repeated input; other languages and emoji
   - pressing a button twice, going back, closing and opening again halfway
   - no internet, slow internet, a server that is off
   - a small phone, large text, dark mode, the keyboard over a field
   - a new user without data, and one with a lot of data
   - two people doing the same thing at the same time, such as taking the last seat
   - someone without permission asking for another person's data
3. Take pictures of the main screens and look at them.
4. Write a test for every bug you find, then fix it. Run all tests again after the last change.
5. Clean up test accounts and data. Never test with real money, real customers or real orders.

Report in a short table: what you tried, what happened, fixed or not. Say plainly what you could not test, such as a real phone or a real payment.
