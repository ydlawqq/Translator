"use client";

import { useState } from "react";
import { Loader2, Save } from "lucide-react";
import { toast } from "sonner";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { getErrorMessage, useApiData } from "@/hooks/use-api";
import { api } from "@/lib/api";
import { formatContextWindow, formatMoney } from "@/lib/format";

export interface SettingsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Refresh workspace-level data after saving. */
  onSaved?: () => void;
}

export function SettingsDialog({
  open,
  onOpenChange,
  onSaved,
}: SettingsDialogProps) {
  const settings = useApiData(() => api.getSettings(), [], open);
  const languages = useApiData(() => api.getLanguages(), [], open);
  const models = useApiData(() => api.getModels(), [], open);
  const health = useApiData(() => api.health(), [], open);
  const providers = useApiData(() => api.getProviders(), [], open);

  const [edits, setEdits] = useState<{ language?: string; model?: string }>({});
  const [saving, setSaving] = useState(false);

  const language =
    edits.language ?? settings.data?.settings.default_target_language ?? "none";
  const model =
    edits.model ?? settings.data?.settings.default_translation_model ?? "none";

  const handleOpenChange = (open: boolean) => {
    if (!open) setEdits({});
    onOpenChange(open);
  };

  const modelList = models.data?.models ?? [];
  const modelsByProvider = new Map<string, typeof modelList>();
  for (const m of modelList) {
    const list = modelsByProvider.get(m.provider_id) ?? [];
    list.push(m);
    modelsByProvider.set(m.provider_id, list);
  }
  const providerNames = new Map(
    (providers.data?.providers ?? []).map((p) => [p.id, p.name])
  );
  const selectedModel = modelList.find((m) => m.model_id === model) ?? null;

  const handleSave = async () => {
    setSaving(true);
    try {
      await api.putSettings({
        default_target_language: language === "none" ? null : language,
        default_translation_model: model === "none" ? null : model,
      });
      toast.success("Настройки сохранены");
      onSaved?.();
      onOpenChange(false);
    } catch (e: unknown) {
      toast.error("Не удалось сохранить настройки", {
        description: getErrorMessage(e),
      });
    } finally {
      setSaving(false);
    }
  };

  const loading = settings.loading || languages.loading || models.loading;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Настройки</DialogTitle>
          <DialogDescription>
            Значения по умолчанию применяются к новым переводам. Ключи API
            настраиваются только на сервере и никогда не отображаются в
            интерфейсе.
          </DialogDescription>
        </DialogHeader>

        {loading ? (
          <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            Загрузка настроек…
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="default-language">Язык перевода по умолчанию</Label>
              <Select
                value={language}
                onValueChange={(v) => setEdits((e) => ({ ...e, language: v }))}
              >
                <SelectTrigger id="default-language" className="w-full">
                  <SelectValue placeholder="Не выбран" />
                </SelectTrigger>
                <SelectContent position="popper">
                  <SelectItem value="none">Не выбран</SelectItem>
                  {(languages.data?.languages ?? []).map((l) => (
                    <SelectItem key={l.code} value={l.code}>
                      {l.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="default-model">Модель перевода по умолчанию</Label>
              <Select
                value={model}
                onValueChange={(v) => setEdits((e) => ({ ...e, model: v }))}
              >
                <SelectTrigger id="default-model" className="w-full">
                  <SelectValue placeholder="Не выбрана" />
                </SelectTrigger>
                <SelectContent position="popper" className="max-h-72">
                  <SelectItem value="none">Не выбрана</SelectItem>
                  {[...modelsByProvider.entries()].map(
                    ([providerId, list]) => (
                      <SelectGroup key={providerId}>
                        <SelectLabel>
                          {providerNames.get(providerId) ?? providerId}
                        </SelectLabel>
                        {list.map((m) => (
                          <SelectItem
                            key={m.model_id}
                            value={m.model_id}
                            disabled={!m.available}
                          >
                            {m.display_name}
                            {m.context_window != null &&
                              ` · ${m.context_window / 1000}K`}
                            {!m.available && " (недоступна)"}
                          </SelectItem>
                        ))}
                      </SelectGroup>
                    )
                  )}
                  {modelList.length === 0 && (
                    <div className="px-2 py-3 text-xs text-muted-foreground">
                      Модели не найдены — проверьте провайдеров на сервере.
                    </div>
                  )}
                </SelectContent>
              </Select>
              {selectedModel?.pricing && (
                <p className="text-xs text-muted-foreground">
                  Вход: {formatMoney(selectedModel.pricing.input_per_1m)} / 1M ·
                  Выход: {formatMoney(selectedModel.pricing.output_per_1m)} / 1M
                  {selectedModel.context_window != null &&
                    ` · Контекст: ${formatContextWindow(selectedModel.context_window)}`}
                </p>
              )}
              {models.error && (
                <p className="text-xs text-destructive">{models.error}</p>
              )}
            </div>

            <Separator />

            <div>
              <p className="mb-2 text-sm font-medium">Состояние backend</p>
              {health.error ? (
                <Alert variant="destructive">
                  <AlertTitle>Backend недоступен</AlertTitle>
                  <AlertDescription>{health.error}</AlertDescription>
                </Alert>
              ) : health.data ? (
                <div className="flex flex-col gap-1.5 rounded-lg border p-3 text-sm">
                  <HealthRow
                    ok={health.data.database}
                    okText="Подключена"
                    failText="Недоступна"
                    label="База данных"
                  />
                  <HealthRow
                    ok={health.data.research_agent_configured}
                    okText="Настроен"
                    failText="Не настроен (RESEARCH_LLM_*)"
                    label="Исследовательский агент"
                  />
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-muted-foreground">
                      Провайдеры перевода
                    </span>
                    <div className="flex flex-wrap justify-end gap-1">
                      {(providers.data?.providers ?? []).map((p) => (
                        <Badge
                          key={p.id}
                          variant="outline"
                          className={
                            p.available
                              ? "border-emerald-600/25 bg-emerald-600/10 text-emerald-700"
                              : "text-muted-foreground"
                          }
                        >
                          {p.name}
                          {p.available ? "" : " (нет ключа)"}
                        </Badge>
                      ))}
                      {(providers.data?.providers ?? []).length === 0 && (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                    <span>Версия</span>
                    <span className="font-mono">{health.data.version}</span>
                  </div>
                </div>
              ) : null}
            </div>
          </div>
        )}

        <DialogFooter>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Отмена
          </Button>
          <Button onClick={() => void handleSave()} disabled={loading || saving}>
            {saving ? (
              <>
                <Loader2 data-icon="inline-start" className="animate-spin" />
                Сохранение…
              </>
            ) : (
              <>
                <Save data-icon="inline-start" />
                Сохранить
              </>
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function HealthRow({
  label,
  ok,
  okText,
  failText,
}: {
  label: string;
  ok: boolean;
  okText: string;
  failText: string;
}) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-muted-foreground">{label}</span>
      <span className="flex items-center gap-1.5">
        <span
          aria-hidden
          className={`size-2 rounded-full ${ok ? "bg-emerald-600" : "bg-destructive"}`}
        />
        {ok ? okText : failText}
      </span>
    </div>
  );
}
