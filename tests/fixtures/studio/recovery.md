# When an upload fails

## After the last attempt
Look at the status on the last line `upload.sh` printed.

- 429 or 5xx: the server was busy or broken. Wait a few minutes, then run the upload again.
- Any other status: the same upload will fail again. Fix the cause first, such as a wrong address
  or an expired sign-in.
