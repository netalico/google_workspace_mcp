import { Container, getContainer } from "@cloudflare/containers";

interface Env {
	WORKSPACE_MCP: DurableObjectNamespace<WorkspaceMcp>;
	GOOGLE_OAUTH_CLIENT_ID: string;
	GOOGLE_OAUTH_CLIENT_SECRET: string;
	GCP_SA_KEY_JSON: string;
}

export class WorkspaceMcp extends Container<Env> {
	defaultPort = 8000;
	// OAuth proxy state (client registrations, issued tokens) is in Firestore and
	// Google credentials are in GCS, so both survive restarts. Live MCP
	// streamable-HTTP sessions are still in-process, and a cold boot is slow, so
	// keep the instance warm through a workday lull.
	sleepAfter = "2h";

	constructor(ctx: DurableObjectState, env: Env) {
		super(ctx, env);
		this.envVars = {
			MCP_ENABLE_OAUTH21: "true",
			WORKSPACE_EXTERNAL_URL: "https://workspace-mcp.netalico.com",
			// 30-day sessions (fork raises the 24h clamp) — hourly re-auth in
			// claude.ai was the team's top complaint. Firestore-backed OAuth
			// proxy state (Fernet-encrypted) survives restarts AND redeploys;
			// authenticates with the same SA key as the GCS credential store.
			SESSION_TIME: "2592000",
			WORKSPACE_MCP_OAUTH_PROXY_STORAGE_BACKEND: "firestore",
			WORKSPACE_MCP_OAUTH_PROXY_FIRESTORE_PROJECT: "netalico-workspace-mcp",
			// claude.ai prefers CIMD over DCR whenever the server advertises it,
			// and that path was never verified working here -- it needs the
			// container to fetch Anthropic's hosted client metadata document.
			// Turning it off drops client_id_metadata_document_supported from the
			// metadata, so Claude falls back to /register (DCR), which is verified.
			WORKSPACE_MCP_OAUTH_PROXY_ENABLE_CIMD: "false",
			PORT: "8000",
			TOOL_TIER: "core",
			WORKSPACE_MCP_CREDENTIAL_STORE_BACKEND: "gcs",
			WORKSPACE_MCP_GCS_BUCKET: "netalico-workspace-mcp-creds",
			WORKSPACE_MCP_BRAND_NAME: "Netalico Workspace MCP",
			GOOGLE_OAUTH_CLIENT_ID: env.GOOGLE_OAUTH_CLIENT_ID,
			GOOGLE_OAUTH_CLIENT_SECRET: env.GOOGLE_OAUTH_CLIENT_SECRET,
			GCP_SA_KEY_JSON: env.GCP_SA_KEY_JSON,
		};
	}
}

export default {
	async fetch(request: Request, env: Env): Promise<Response> {
		// Single shared instance. OAuth proxy state is Firestore-backed and
		// credentials are GCS-backed, but MCP streamable-HTTP session IDs live
		// in the container's memory, so every request must land on the same one.
		return getContainer(env.WORKSPACE_MCP, "main").fetch(request);
	},

	async scheduled(_controller: ScheduledController, env: Env): Promise<void> {
		// Keep-warm: a cold boot (Python on 0.25 vCPU) takes longer than
		// claude.ai's connector timeout, so never let the container sleep.
		// Idle CPU is usage-billed; always-on costs ~$7/mo in memory+disk.
		await getContainer(env.WORKSPACE_MCP, "main").fetch(
			new Request("http://container/health"),
		);
	},
};
