import { useCallback, useEffect, useState } from "react";
import {
  discoverProviderModels,
  fetchProviderCatalog,
  saveProviderConfig,
  testSavedProvider,
} from "./api";
import type { DiscoveredModel, LLMProviderId, ProviderCatalogEntry } from "./types";

interface ModelSelectorProps {
  workspaceId: string;
  accessToken: string;
  onSelect?: (selection: { provider: LLMProviderId; model: string }) => void;
}

export function ModelSelector({ workspaceId, accessToken, onSelect }: ModelSelectorProps) {
  const [providers, setProviders] = useState<ProviderCatalogEntry[]>([]);
  const [selectedProvider, setSelectedProvider] = useState<LLMProviderId>("ollama");
  const [models, setModels] = useState<DiscoveredModel[]>([]);
  const [selectedModel, setSelectedModel] = useState<string>("");
  const [baseUrl, setBaseUrl] = useState<string>("http://127.0.0.1:11434");
  const [apiKey, setApiKey] = useState<string>("");
  const [statusMessage, setStatusMessage] = useState<string>("");
  const [errorMessage, setErrorMessage] = useState<string>("");
  const [loadingModels, setLoadingModels] = useState<boolean>(false);

  const activeEntry = providers.find((p) => p.id === selectedProvider);

  const refreshCatalog = useCallback(async () => {
    try {
      const resp = await fetchProviderCatalog(workspaceId, accessToken);
      setProviders(resp.data.providers);
      setSelectedProvider(resp.data.default_provider || "ollama");
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : "Failed to load providers.");
    }
  }, [workspaceId, accessToken]);

  const loadModels = useCallback(
    async (provider: LLMProviderId, overrideKey?: string) => {
      setLoadingModels(true);
      setErrorMessage("");
      setStatusMessage("");
      try {
        const entry = providers.find((p) => p.id === provider);
        const resp = await discoverProviderModels(workspaceId, accessToken, {
          provider,
          provider_id: entry?.workspace_provider_id ?? null,
          base_url: provider === "ollama" ? baseUrl : null,
          api_key: overrideKey || apiKey || null,
        });
        if (resp.data.models.length > 0) {
          setModels(resp.data.models);
          const first = resp.data.models[0].id;
          setSelectedModel(first);
          onSelect?.({ provider, model: first });
          setStatusMessage(`Discovered ${resp.data.models.length} model(s) from ${provider}.`);
        } else {
          setModels([]);
          setSelectedModel("");
          setErrorMessage(resp.data.error || `No models returned by ${provider}.`);
        }
      } catch (err) {
        setModels([]);
        setErrorMessage(err instanceof Error ? err.message : "Model discovery failed.");
      } finally {
        setLoadingModels(false);
      }
    },
    [workspaceId, accessToken, providers, baseUrl, apiKey, onSelect],
  );

  useEffect(() => {
    void refreshCatalog();
  }, [refreshCatalog]);

  useEffect(() => {
    if (providers.length > 0) {
      void loadModels(selectedProvider);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedProvider, providers.length]);

  const handleSaveAndTest = async () => {
    if (!selectedModel) {
      setErrorMessage("Select a model before saving configuration.");
      return;
    }
    setErrorMessage("");
    setStatusMessage("Saving encrypted configuration...");
    try {
      const saved = await saveProviderConfig(workspaceId, accessToken, {
        provider_type: selectedProvider,
        display_name: activeEntry?.label ?? selectedProvider,
        base_url: selectedProvider === "ollama" ? baseUrl : undefined,
        alias: `${selectedProvider}-default`,
        model_name: selectedModel,
        api_key: selectedProvider === "ollama" ? undefined : apiKey || undefined,
        is_default: true,
      });
      setApiKey(""); // Clear secret from browser memory immediately after save.
      const check = await testSavedProvider(workspaceId, accessToken, saved.data.id);
      if (check.data.reachable && check.data.authenticated !== false) {
        setStatusMessage(
          `Saved & connected (${check.data.latency_ms ?? 0} ms, ${check.data.model_count ?? 0} models).`,
        );
      } else {
        setErrorMessage(
          check.data.reason ||
            check.data.error_code ||
            check.data.error ||
            "Saved, but connectivity check failed.",
        );
      }
      await refreshCatalog();
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : "Failed to save provider config.");
    }
  };

  return (
    <section className="card model-selector">
      <div className="row-between">
        <h2>Model Selection</h2>
        <span className="badge">Defaults to Ollama when available</span>
      </div>

      <div className="field-grid">
        <label className="field">
          <span>Provider</span>
          <select
            value={selectedProvider}
            onChange={(e) => setSelectedProvider(e.target.value as LLMProviderId)}
          >
            {providers.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
                {p.is_default ? " (Default)" : ""}
                {p.local
                  ? p.reachable
                    ? " — Online"
                    : " — Offline"
                  : p.configured
                    ? " — Configured"
                    : " — Needs Key"}
              </option>
            ))}
          </select>
        </label>

        <label className="field">
          <span>Model</span>
          <select
            value={selectedModel}
            disabled={loadingModels || models.length === 0}
            onChange={(e) => {
              setSelectedModel(e.target.value);
              onSelect?.({ provider: selectedProvider, model: e.target.value });
            }}
          >
            {models.length === 0 ? (
              <option value="">{loadingModels ? "Discovering models..." : "No models discovered"}</option>
            ) : (
              models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                </option>
              ))
            )}
          </select>
        </label>
      </div>

      {selectedProvider === "ollama" ? (
        <label className="field">
          <span>Local Ollama URL</span>
          <input
            type="url"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="http://127.0.0.1:11434"
          />
        </label>
      ) : (
        <label className="field">
          <span>API Key (encrypted at rest; never returned)</span>
          <input
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder={`Enter ${activeEntry?.label ?? selectedProvider} API key`}
            autoComplete="off"
          />
        </label>
      )}

      <div className="actions">
        <button type="button" onClick={() => void loadModels(selectedProvider)} disabled={loadingModels}>
          {loadingModels ? "Refreshing..." : "Refresh Models"}
        </button>
        <button type="button" className="primary" onClick={() => void handleSaveAndTest()}>
          Save &amp; Test Connectivity
        </button>
      </div>

      {statusMessage && <p className="hint-ok">{statusMessage}</p>}
      {errorMessage && <p className="hint-err">{errorMessage}</p>}
    </section>
  );
}
