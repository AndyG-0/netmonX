Put the private SSH key for the router here as `router_key` (chmod 600).
Its public half goes in the router UI: Administration → System → Authorized Keys.
`known_hosts` holds the router's and mesh nodes' SSH host keys, which the collector checks (`scripts/setup.sh`
writes it; see the README). The collector container mounts this whole folder read-only, so keep only these files here.
Everything in this folder except this README is ignored by git.
