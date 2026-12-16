# Test plan

Manual test script for the endpoints implemented in `java-app-mock`. API tests require a valid session: `SessionFilter` requires `X-Session-Id` on every `/api/**` route, except `/api/sessions` and its subroutes. Actuator does not require a session.

## Setup

From PowerShell, in `src/1-input/java-app-mock`:

```powershell
.\mvnw.cmd clean test
.\mvnw.cmd spring-boot:run
```

The H2 database is in memory. Restarting the application reloads the initial state from `data.sql`: users 1-3, accounts 1-3 and seed transactions. Account 1 starts with `1500.00`; account 2, with `850.50`. New IDs start at 100.

In another PowerShell terminal, define this function. It adds the session automatically when `$script:SessionId` has a value; it can send a JSON body and also shows error responses:

```powershell
function Call($method, $url, $body = $null) {
  $p = @{ Uri = "http://localhost:8080$url"; Method = $method; ContentType = "application/json; charset=utf-8"; UseBasicParsing = $true }
  if ($null -ne $body) { $p.Body = [Text.Encoding]::UTF8.GetBytes($body) }
  if ($script:SessionId) { $p.Headers = @{ "X-Session-Id" = $script:SessionId } }
  try {
    $r = Invoke-WebRequest @p
    $c = $r.Content
    if ($c -is [byte[]]) { $c = [Text.Encoding]::UTF8.GetString($c) }
    else { $c = [Text.Encoding]::UTF8.GetString([Text.Encoding]::GetEncoding(28591).GetBytes($c)) }
    "$($r.StatusCode)  $c"
  } catch {
    $resp = $_.Exception.Response
    if ($resp) {
      $sr = New-Object IO.StreamReader($resp.GetResponseStream(), [Text.Encoding]::UTF8)
      "$([int]$resp.StatusCode)  $($sr.ReadToEnd())"
    } else { "ERROR: $($_.Exception.Message)" }
  }
}

$script:SessionId = $null
$session = Invoke-RestMethod -Method Post -Uri "http://localhost:8080/api/sessions" -ContentType "application/json" -Body '{"userId":1}'
$script:SessionId = $session.sessionId
$session
```

You should get an active session and keep `$script:SessionId` during the protected tests. The example uses seed user 1. To check the H2 state visually: `http://localhost:8080/h2-console` (JDBC URL: `jdbc:h2:mem:bankdb`, user `sa`, empty password).

## 1. Sessions

| # | Test | Command | Expected result |
|---|---|---|---|
| 1.1 | Create a session for an existing user | Already run in the setup; repeat `Invoke-RestMethod -Method Post -Uri "http://localhost:8080/api/sessions" -ContentType "application/json" -Body '{"userId":1}'` | `201 Created`; `sessionId`, `userId`, `createdAt`, `expiresAt`, `active: true` |
| 1.2 | Get a valid session | `Call GET "/api/sessions/$script:SessionId"` | `200 OK`, active session |
| 1.3 | Create a session without `userId` | `Call POST /api/sessions '{}'` | `400 Bad Request`, `userId` validation |
| 1.4 | Create a session with a non-existent user | `Call POST /api/sessions '{"userId":999}'` | `404 Not Found` |
| 1.5 | Get a non-existent session | `Call GET /api/sessions/no-existe` | `404 Not Found` |
| 1.6 | Close a valid session | First create a session for user 2 and keep it in `$s2`; then `Call DELETE "/api/sessions/$($s2.sessionId)"` | `204 No Content` |
| 1.7 | Get a closed session | `Call GET "/api/sessions/$($s2.sessionId)"` | `400 Bad Request` (session closed or expired) |
| 1.8 | Close an already closed session | `Call DELETE "/api/sessions/$($s2.sessionId)"` | `400 Bad Request` |

Setup for cases 1.6-1.8:

```powershell
$s2 = Invoke-RestMethod -Method Post -Uri "http://localhost:8080/api/sessions" -ContentType "application/json" -Body '{"userId":2}'
```

## 2. Users

| # | Test | Command | Expected result |
|---|---|---|---|
| 2.1 | List users | `Call GET /api/users` | `200 OK`, 3 users in the initial state |
| 2.2 | Get an existing user | `Call GET /api/users/1` | `200 OK`, Laura Martínez and `laura@example.com` |
| 2.3 | Get a non-existent user | `Call GET /api/users/999` | `404 Not Found` |
| 2.4 | Create a valid user | `Call POST /api/users '{"name":"Test User","email":"test@example.com"}'` | `201 Created`, ID generated from 100 |
| 2.5 | Repeat the email | Repeat command 2.4 | `400 Bad Request` for a duplicate email |
| 2.6 | Create without a name | `Call POST /api/users '{"email":"sin-nombre@example.com"}'` | `400 Bad Request`, `name` validation error |
| 2.7 | Create without an email | `Call POST /api/users '{"name":"Test User"}'` | `400 Bad Request`, `email` validation error |
| 2.8 | Create with an invalid email | `Call POST /api/users '{"name":"Test User","email":"no-es-email"}'` | `400 Bad Request`, invalid email format |
| 2.9 | Send malformed JSON | `Call POST /api/users '{"name":'` | `400 Bad Request` |

## 3. Accounts and movements

| # | Test | Command | Expected result |
|---|---|---|---|
| 3.1 | List accounts | `Call GET /api/accounts` | `200 OK`, 3 initial accounts |
| 3.2 | Get an existing account | `Call GET /api/accounts/1` | `200 OK`, balance `1500.00` |
| 3.3 | Get a non-existent account | `Call GET /api/accounts/999` | `404 Not Found` |
| 3.4 | Create a valid account | `Call POST /api/accounts '{"userId":1}'` | `201 Created`, balance `0`, IBAN and ID generated |
| 3.5 | Create an account without `userId` | `Call POST /api/accounts '{}'` | `400 Bad Request`, `userId` validation |
| 3.6 | Create an account for a non-existent user | `Call POST /api/accounts '{"userId":999}'` | `404 Not Found` |
| 3.7 | Deposit into account 1 | `Call POST /api/accounts/1/deposit '{"amount":200,"concept":"Prueba"}'` | `200 OK`, balance `1700.00` |
| 3.8 | Deposit a zero amount | `Call POST /api/accounts/1/deposit '{"amount":0}'` | `400 Bad Request`, minimum amount `0.01` |
| 3.9 | Deposit a negative amount | `Call POST /api/accounts/1/deposit '{"amount":-5}'` | `400 Bad Request` |
| 3.10 | Deposit without an amount | `Call POST /api/accounts/1/deposit '{}'` | `400 Bad Request`, `amount` validation |
| 3.11 | Deposit into a non-existent account | `Call POST /api/accounts/999/deposit '{"amount":10}'` | `404 Not Found` |
| 3.12 | Withdraw from account 1 | `Call POST /api/accounts/1/withdraw '{"amount":50,"concept":"Prueba"}'` | `200 OK`, balance `1650.00` after 3.7 |
| 3.13 | Withdraw more than the balance | `Call POST /api/accounts/1/withdraw '{"amount":99999}'` | `400 Bad Request`, balance unchanged |
| 3.14 | Withdraw a zero or negative amount | `Call POST /api/accounts/1/withdraw '{"amount":0}'` and repeat with `-1` | `400 Bad Request` in both cases |
| 3.15 | Withdraw without an amount | `Call POST /api/accounts/1/withdraw '{}'` | `400 Bad Request`, `amount` validation |
| 3.16 | Withdraw from a non-existent account | `Call POST /api/accounts/999/withdraw '{"amount":1}'` | `404 Not Found` |
| 3.17 | Get the movements | `Call GET /api/accounts/1/transactions` | `200 OK`, paginated response with the account's movements |
| 3.18 | Get a page of size 1 | `Call GET "/api/accounts/1/transactions?page=0&size=1"` | `200 OK`, `content` contains at most 1 movement |
| 3.19 | History of a non-existent account | `Call GET /api/accounts/999/transactions` | `404 Not Found` |

Run 3.2 before the deposits and withdrawals to check the initial balance. Account 1 has two seed movements; after 3.7 and 3.12 it will have two more.

## 4. Transfers

To check deterministic balances, restart the application and create the session again after finishing the account tests. The state goes back to `1500.00` in account 1 and `850.50` in account 2.

| # | Test | Command | Expected result |
|---|---|---|---|
| 4.1 | Valid transfer | `Call POST /api/transfers '{"fromAccountId":1,"toAccountId":2,"amount":100,"concept":"Prueba"}'` | `200 OK`, final balances `1400.00` and `950.50` |
| 4.2 | Insufficient balance | `Call POST /api/transfers '{"fromAccountId":1,"toAccountId":2,"amount":99999}'` | `400 Bad Request`, both balances unchanged |
| 4.3 | Non-existent source account | `Call POST /api/transfers '{"fromAccountId":999,"toAccountId":2,"amount":10}'` | `404 Not Found` |
| 4.4 | Non-existent destination account | `Call POST /api/transfers '{"fromAccountId":1,"toAccountId":999,"amount":10}'` | `404 Not Found`, account 1 keeps its balance |
| 4.5 | Same source and destination | `Call POST /api/transfers '{"fromAccountId":1,"toAccountId":1,"amount":10}'` | `400 Bad Request` |
| 4.6 | Missing amount | `Call POST /api/transfers '{"fromAccountId":1,"toAccountId":2}'` | `400 Bad Request`, `amount` validation |
| 4.7 | Missing IDs | `Call POST /api/transfers '{"amount":10}'` | `400 Bad Request`, source and destination validation |
| 4.8 | Zero amount | `Call POST /api/transfers '{"fromAccountId":1,"toAccountId":2,"amount":0}'` | `400 Bad Request` |
| 4.9 | Negative amount | `Call POST /api/transfers '{"fromAccountId":1,"toAccountId":2,"amount":-10}'` | `400 Bad Request` |
| 4.10 | Optional concept | `Call POST /api/transfers '{"fromAccountId":1,"toAccountId":2,"amount":5}'` | `200 OK`; the transfer completes without a concept |

After transfer 4.1, two transactions must be recorded, a `TRANSFER_OUT` for account 1 and a `TRANSFER_IN` for account 2. It can be checked in H2 with:

```sql
SELECT id, type, amount, account_id FROM transactions ORDER BY id;
```

## 5. Transactions and Actuator

| # | Test | Command | Expected result |
|---|---|---|---|
| 5.1 | Get an existing transaction | `Call GET /api/transactions/1` | `200 OK`, seed transaction |
| 5.2 | Get a non-existent transaction | `Call GET /api/transactions/999` | `404 Not Found` |
| 5.3 | Non-numeric transaction ID | `Call GET /api/transactions/no-es-id` | `400 Bad Request` |
| 5.4 | App health | `Call GET /actuator/health` | `200 OK`, status `UP` |
| 5.5 | App information | `Call GET /actuator/info` | `200 OK` |

## 6. Session and route errors

These cases check the session filter and must be run after saving the active session ID in `$activeSessionId`:

```powershell
$activeSessionId = $script:SessionId
$script:SessionId = $null
Call GET /api/users
$script:SessionId = "sesion-inexistente"
Call GET /api/users
$script:SessionId = $s2.sessionId
Call GET /api/users
$script:SessionId = $activeSessionId
```

| # | Test | Expected result |
|---|---|---|
| 6.1 | Call `/api/users` without `X-Session-Id` | `400 Bad Request`; the filter rejects the request before the controller |
| 6.2 | Call `/api/users` with an unknown session ID | `400 Bad Request`; invalid or expired session |
| 6.3 | Reuse the session closed in 1.6 on a protected route | `400 Bad Request` |
| 6.4 | Request a non-existent route, for example `Call GET /api/no-existe` with a valid session | `404 Not Found` |

The body of the filter's errors may vary depending on the Spring container; mainly check the HTTP code. Validation errors handled by the application include the `errors` field; non-existent resources return `404`.

## Completion criteria

The test passes when every case returns the indicated status, rejected operations do not change balances and correct operations update balances and their movements. To repeat the plan from scratch, stop and start the application again; since it uses in-memory H2, the seed data is regenerated and previous sessions are no longer valid.
