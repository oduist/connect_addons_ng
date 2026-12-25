# connect_asterisk

[Design and contracts](../specs/connect_asterisk.md)

Keep customer PBXs independent of the external AMI sidecar. Verify
authentication and replay handling on both sides of the HTTP contract.
Run the agent tests in `deploy/agent/tests/`. For a main-branch release
check both amd64 and arm64 builds of the agent.
