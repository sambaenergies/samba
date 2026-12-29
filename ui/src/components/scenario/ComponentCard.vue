<script setup lang="ts">
import { computed } from "vue";

import { COMPONENT_FIELDS, type FieldSpec } from "@/components/scenario/componentFields";
import { useScenarioStore } from "@/stores/scenario";
import { toNumberOrNull } from "@/utils/forms";

const props = defineProps<{
  name: string;
}>();

const scenario = useScenarioStore();

const friendlyName = computed(() =>
  props.name.replace(/_/g, " ").replace(/\b\w/g, (match: string) => match.toUpperCase()),
);

// Components are heterogeneous; bind dynamically against the draft object. An
// optional component the scenario leaves out is null.
const state = computed(
  () => scenario.draft.components[props.name as keyof typeof scenario.draft.components] as Record<string, unknown> | null,
);

const fields = computed(() => COMPONENT_FIELDS[props.name] ?? []);

// The inverter is a required component (no `enabled` flag): always shown.
const hasToggle = computed(() => state.value == null || "enabled" in state.value);
const isOn = computed({
  get: () => !hasToggle.value || state.value?.enabled === true,
  set: (on: boolean) => {
    if (state.value) {
      state.value.enabled = on;
    } else if (on) {
      scenario.addComponent(props.name);
    }
  },
});

function fieldId(key: string): string {
  return `${props.name}-${key}`;
}

function isUnlisted(field: FieldSpec): boolean {
  const value = state.value?.[field.key];
  return value != null && !field.options?.includes(String(value));
}

function setNumber(key: string, event: Event) {
  if (!state.value) {
    return;
  }
  const value = toNumberOrNull(event);
  state.value[key] = value;
  // The backend ignores a storage capacity unless the sizing is fixed.
  if (props.name === "thermal_storage" && key === "capacity_kwh_th") {
    state.value.sizing = value === null ? "investment" : "fixed";
  }
}
</script>

<template>
  <div class="rounded-lg border border-slate-200">
    <div class="flex items-center justify-between border-b border-slate-200 px-3 py-2">
      <h3 class="text-sm font-medium">{{ friendlyName }}</h3>
      <label v-if="hasToggle" class="inline-flex items-center gap-2 text-xs">
        <input v-model="isOn" type="checkbox" />
        <span>Enabled</span>
      </label>
      <span v-else class="text-xs text-slate-400">required</span>
    </div>

    <div v-if="isOn && state" class="grid grid-cols-2 gap-3 px-3 py-3">
      <div v-for="field in fields" :key="field.key">
        <label class="mb-1 block text-xs font-medium" :for="fieldId(field.key)">{{ field.label }}</label>

        <select
          v-if="field.kind === 'select'"
          :id="fieldId(field.key)"
          v-model="state[field.key]"
          class="w-full rounded border border-slate-300 px-2 py-1"
        >
          <option v-if="isUnlisted(field)" :value="state[field.key]" disabled>{{ state[field.key] }} (not available)</option>
          <option v-for="opt in field.options" :key="opt" :value="opt">{{ opt }}</option>
        </select>

        <div v-else-if="field.kind === 'bool'" class="inline-flex items-center gap-2 py-1 text-xs">
          <input :id="fieldId(field.key)" v-model="state[field.key]" type="checkbox" />
        </div>

        <input
          v-else-if="field.kind === 'text'"
          :id="fieldId(field.key)"
          v-model="state[field.key]"
          type="text"
          class="w-full rounded border border-slate-300 px-2 py-1"
        />

        <input
          v-else
          :id="fieldId(field.key)"
          :value="state[field.key]"
          type="number"
          :step="field.step ?? 'any'"
          class="w-full rounded border border-slate-300 px-2 py-1"
          @input="setNumber(field.key, $event)"
        />
      </div>
    </div>
  </div>
</template>
