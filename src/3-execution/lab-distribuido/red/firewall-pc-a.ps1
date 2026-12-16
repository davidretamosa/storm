# Windows firewall on PC A: lets in, from the lab network (192.168.10.0/24),
# ping and the NodePorts of the bankapp (30081) and Prometheus (30090).
# PowerShell as administrator. It can be repeated: it first deletes the "STORM lab" rules.
# (The k3s ports 6443/tcp, 10250/tcp and 8472/udp are between pcb and pcc: the Ubuntu
#  firewall is off by default and the Windows one does not filter VM traffic, so they are not needed here.)
Remove-NetFirewallRule -DisplayName "STORM lab*" -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName "STORM lab - ping" -Direction Inbound -Protocol ICMPv4 -IcmpType 8 -RemoteAddress 192.168.10.0/24 -Action Allow
New-NetFirewallRule -DisplayName "STORM lab - bankapp y Prometheus" -Direction Inbound -Protocol TCP -LocalPort 30081,30090 -RemoteAddress 192.168.10.0/24 -Action Allow
# If "Cancel" was ever clicked on the firewall prompt when installing Docker Desktop, Windows
# creates rules that BLOCK com.docker.backend.exe (the one serving the NodePorts) on Public networks,
# and a block beats any allow: they are disabled (Enable-NetFirewallRule to undo it).
Get-NetFirewallRule -DisplayName "com.docker.backend.exe" -ErrorAction SilentlyContinue |
  Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' } | Disable-NetFirewallRule
