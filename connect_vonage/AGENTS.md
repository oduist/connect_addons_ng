# connect_vonage

[Design and contracts](../specs/connect_vonage.md)

Render provider-owned NCCO actions and keep the Client SDK phone separate from the
server-side Messages API. Check signed callback JWTs and validate the payload hash when
supplied. Cover missing and invalid credentials in tests.

Exercise NCCO rendering, extension links and JWT-authenticated recording downloads.
