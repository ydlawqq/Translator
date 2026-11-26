"use client";

import { useMemo, useState } from "react";
import { ChevronLeft, Coins, Loader2, Languages } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { getErrorMessage, useApiData } from "@/hooks/use-api";
import {
  api,
  type EstimateCostResponse,
  type ModelInfo,
  type Paper,
  type TranslationMode,
} from "@/lib/api";
import { formatContextWindow, formatMoney, formatNumber } from "@/lib/format";

const MODE_OPTIONS: { value: TranslationMode; label: string }[] = [
  { value: "auto", label: "Авто" },
  { value: "latex", label: "Из исходников LaTeX" },
  { value: "pdf", label: "Из PDF" },
];

export interface TranslationFormPanelProps {
  paper: Paper;
  onBack: () => void;
  /** Called after the backend accepts (202) the new translation task. */
  onStarted: (taskId: string) => void;
}

export function TranslationFormPanel({
  paper,
  onBack,
  onStarted,
}: TranslationFormPanelProps) {
  const languages = useApiData(() => api.getLanguages(), []);
  const providers = useApiData(() => api.getProviders(), []);
  const settings = useApiData(() => api.getSettings(), []);

  const [pickedProviderId, setPickedProviderId] = useState<string | null>(null);
  const [pickedModelId, setPickedModelId] = useState<string | null>(null);
  const [pickedLanguage, setPickedLanguage] = useState<string | null>(null);
  const [mode, setMode] = useState<TranslationMode>("auto");
  const [budget, setBudget] = useState("");
  const [estimate, setEstimate] = useState<EstimateCostResponse | null>(null);
  const [estimateUnavailable, setEstimateUnavailable] = useState<string | null>(null);
  const [estimating, setEstimating] = useState(false);
  const [creating, setCreating] = useState(false);

  const providerList = useMemo(
    () => providers.data?.providers ?? [],
    [providers.data]
  );
  const languageList = useMemo(
    () => languages.data?.languages ?? [],
    [languages.data]
  );
  const defaultModelId =
    settings.data?.settings.default_translation_model ?? null;

  const autoProviderId = useMemo(() => {
    const wantedProvider = defaultModelId?.split("/")[0] ?? null;
    return (
      providerList.find((p) => p.id === wantedProvider && p.available)?.id ??
      providerList.find((p) => p.available)?.id ??
      null
    );
  }, [providerList, defaultModelId]);

  const providerId = pickedProviderId ?? autoProviderId;

  const models = useApiData(
    () => api.getModels(providerId ?? undefined),
    [providerId],
    providerId !== null
  );
  const modelList = useMemo(
    () => models.data?.models ?? [],
    [models.data]
  );

  const autoModelId = useMemo(() => {
    const available = modelList.filter((m) => m.available);
    if (available.length === 0) return null;
    return (
      available.find((m) => m.model_id === defaultModelId)?.model_id ??
      available[0].model_id
    );
  }, [modelList, defaultModelId]);

  const modelId =
    pickedModelId !== null && modelList.some((m) => m.model_id === pickedModelId)
      ? pickedModelId
      : autoModelId;

  const language =
    pickedLanguage ??
    settings.data?.settings.default_target_language ??
    "ru";

  const selectedModel: ModelInfo | null =
    modelList.find((m) => m.model_id === modelId) ?? null;
  const selectedProvider =
    providerList.find((p) => p.id === providerId) ?? null;
  const languageName =
    languageList.find((l) => l.code === language)?.name ?? language;

  const handleEstimate = async () => {
    if (!modelId || !language) return;
    setEstimate(null);
    setEstimateUnavailable(null);
    setEstimating(true);
    try {
      const result = await api.estimateCost({
        model_id: modelId,
        arxiv_id: paper.arxiv_id,
        target_language: language,
      });
      setEstimate(result);
    } catch (e: unknown) {
      const message = getErrorMessage(e);
      setEstimateUnavailable(message);
      toast.error("Не удалось оценить стоимость", { description: message });
    } finally {
      setEstimating(false);
    }
  };

  const handleCreate = async () => {
    if (!modelId || !language || creating) return;
    const budgetTrimmed = budget.trim();
    let budgetValue: number | null = null;
    if (budgetTrimmed) {
      budgetValue = Number.parseFloat(budgetTrimmed);
      if (!Number.isFinite(budgetValue) || budgetValue <= 0) {
        toast.error("Лимит бюджета должен быть положительным числом (USD)");
        return;
      }
    }
    setCreating(true);
    try {
      const created = await api.createTranslation({
        arxiv_id: paper.arxiv_id,
        target_language: language,
        model_id: modelId,
        settings: { mode },
        budget_limit_usd: budgetValue,
      });
      toast.success("Задача перевода создана");
      onStarted(created.task_id);
    } catch (e: unknown) {
      toast.error("Не удалось запустить перевод", {
        description: getErrorMessage(e),
      });
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className="flex flex-col gap-5 px-5 py-5">
        <div>
          <h2 className="text-sm leading-snug font-medium">
            {paper.title}
          </h2>
          <p className="mt-1 font-mono text-xs text-muted-foreground">
            {paper.arxiv_id}
          </p>
        </div>

        <Separator />

        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="target-language">Язык перевода</Label>
            <Select
              value={language}
              onValueChange={(v) => {
                setPickedLanguage(v);
                setEstimate(null);
                setEstimateUnavailable(null);
              }}
              disabled={languages.loading}
            >
              <SelectTrigger id="target-language" className="w-full">
                <SelectValue
                  placeholder={languages.loading ? "Загрузка…" : "Выберите язык"}
                />
              </SelectTrigger>
              <SelectContent position="popper">
                {languageList.map((l) => (
                  <SelectItem key={l.code} value={l.code}>
                    {l.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {languages.error && (
              <p className="text-xs text-destructive">{languages.error}</p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="provider">Провайдер</Label>
            <Select
              value={providerId ?? undefined}
              onValueChange={(v) => {
                setPickedProviderId(v);
                setPickedModelId(null);
                setEstimate(null);
                setEstimateUnavailable(null);
              }}
              disabled={providers.loading || providerList.length === 0}
            >
              <SelectTrigger id="provider" className="w-full">
                <SelectValue
                  placeholder={providers.loading ? "Загрузка…" : "Выберите провайдера"}
                />
              </SelectTrigger>
              <SelectContent position="popper">
                {providerList.map((p) => (
                  <SelectItem key={p.id} value={p.id} disabled={!p.available}>
                    {p.name}
                    {!p.available && " (недоступен)"}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {selectedProvider?.message && (
              <p className="text-xs text-amber-700">{selectedProvider.message}</p>
            )}
            {providers.error && (
              <p className="text-xs text-destructive">{providers.error}</p>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="model">Модель</Label>
            <Select
              value={modelId ?? undefined}
              onValueChange={(v) => {
                setPickedModelId(v);
                setEstimate(null);
                setEstimateUnavailable(null);
              }}
              disabled={providerId === null || models.loading || modelList.length === 0}
            >
              <SelectTrigger id="model" className="w-full">
                <SelectValue
                  placeholder={
                    providerId === null
                      ? "Сначала выберите провайдера"
                      : models.loading
                        ? "Загрузка…"
                        : "Выберите модель"
                  }
                />
              </SelectTrigger>
              <SelectContent position="popper">
                {modelList.map((m) => (
                  <SelectItem key={m.model_id} value={m.model_id} disabled={!m.available}>
                    {m.display_name}
                    {m.context_window != null && ` · ${m.context_window / 1000}K`}
                    {!m.available && " (недоступна)"}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {models.loading && providerId !== null && (
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <Loader2 className="size-3 animate-spin" /> Загрузка моделей…
              </div>
            )}
            {models.error && (
              <p className="text-xs text-destructive">{models.error}</p>
            )}

            {selectedModel && (
              <div className="mt-1 rounded-lg bg-muted/60 px-3 py-2 text-xs text-muted-foreground">
                <p className="font-mono text-[11px] text-foreground/80">
                  {selectedModel.model_id}
                </p>
                {selectedModel.description && (
                  <p className="mt-1">{selectedModel.description}</p>
                )}
                <p className="mt-1">
                  {selectedModel.context_window != null &&
                    `Контекст: ${formatContextWindow(selectedModel.context_window)} · `}
                  {selectedModel.pricing
                    ? `Вход: ${formatMoney(selectedModel.pricing.input_per_1m, selectedModel.pricing.currency)} / 1M · Выход: ${formatMoney(selectedModel.pricing.output_per_1m, selectedModel.pricing.currency)} / 1M`
                    : "Цены не заданы — оценка стоимости недоступна"}
                </p>
                {!selectedModel.available && selectedModel.message && (
                  <p className="mt-1 text-amber-700">{selectedModel.message}</p>
                )}
              </div>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="mode">Режим</Label>
            <Select
              value={mode}
              onValueChange={(v) => setMode(v as TranslationMode)}
            >
              <SelectTrigger id="mode" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent position="popper">
                {MODE_OPTIONS.map((o) => (
                  <SelectItem key={o.value} value={o.value}>
                    {o.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="budget">Лимит бюджета (USD), необязательно</Label>
            <Input
              id="budget"
              type="number"
              inputMode="decimal"
              min={0.01}
              step={0.01}
              placeholder="Без лимита"
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
            />
          </div>

          <div className="rounded-lg border p-3">
            <div className="flex items-center justify-between gap-2">
              <p className="text-sm font-medium">Стоимость</p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void handleEstimate()}
                disabled={!modelId || !language || estimating}
              >
                {estimating ? (
                  <Loader2 data-icon="inline-start" className="animate-spin" />
                ) : (
                  <Coins data-icon="inline-start" />
                )}
                Оценить стоимость
              </Button>
            </div>
            {estimate && estimate.cost_estimation_available && (
              <div className="mt-2 space-y-0.5 text-xs text-muted-foreground">
                {estimate.estimated_input_tokens != null && (
                  <p>
                    ≈ {formatNumber(estimate.estimated_input_tokens)} входных
                    токенов
                  </p>
                )}
                {estimate.estimated_output_tokens != null && (
                  <p>
                    ≈ {formatNumber(estimate.estimated_output_tokens)} выходных
                    токенов
                  </p>
                )}
                {estimate.estimated_cost != null && (
                  <p className="font-medium text-foreground">
                    ≈ {formatMoney(estimate.estimated_cost, estimate.currency)}
                    {languageName ? ` · перевод на «${languageName}»` : ""}
                  </p>
                )}
              </div>
            )}
            {estimate && !estimate.cost_estimation_available && (
              <p className="mt-2 text-xs text-amber-700">
                Оценка недоступна
                {estimate.message ? `: ${estimate.message}` : ""}
              </p>
            )}
            {!estimate && estimateUnavailable && (
              <p className="mt-2 text-xs text-amber-700">
                Оценка недоступна: {estimateUnavailable}
              </p>
            )}
            {!estimate && !estimateUnavailable && !estimating && (
              <p className="mt-2 text-xs text-muted-foreground">
                Оценка запрашивает документ с arXiv и считает токены по выбранной
                модели.
              </p>
            )}
          </div>
        </div>

        <div className="mt-auto flex flex-col gap-2 pt-2">
          <Button
            size="lg"
            onClick={() => void handleCreate()}
            disabled={!modelId || !language || creating}
          >
            {creating ? (
              <>
                <Loader2 data-icon="inline-start" className="animate-spin" />
                Создание задачи…
              </>
            ) : (
              <>
                <Languages data-icon="inline-start" />
                Перевести
              </>
            )}
          </Button>
          <Button variant="ghost" onClick={onBack}>
            <ChevronLeft data-icon="inline-start" />
            Назад к статье
          </Button>
        </div>
      </div>
    </div>
  );
}
