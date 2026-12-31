import { PageHeader } from "../components/UI";
import { ModelSelector } from "../ModelSelector";

export function ModelManagementPage({ ws, token }: { ws: string; token: string }) {
  return (
    <>
      <PageHeader
        title="Model Management"
        subtitle="Configure Ollama, Groq, Google Gemini, DeepSeek, and OpenAI with automatic model discovery and encrypted BYOK storage."
      />
      <ModelSelector workspaceId={ws} accessToken={token} />
    </>
  );
}
