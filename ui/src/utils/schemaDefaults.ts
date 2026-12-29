import schema from "../../contract/scenario.schema.json";

interface SchemaNode {
  $ref?: string;
  anyOf?: SchemaNode[];
  type?: string;
  default?: unknown;
  items?: SchemaNode;
  properties?: Record<string, SchemaNode>;
}

const root = schema as unknown as SchemaNode & { $defs: Record<string, SchemaNode> };

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Follow `$ref`, and `anyOf: [X, null]` (how the schema spells an optional X). */
function resolveNode(node: SchemaNode): SchemaNode {
  if (node.$ref) {
    return resolveNode(root.$defs[node.$ref.replace("#/$defs/", "")]);
  }
  const option = node.anyOf?.find((candidate) => candidate.type !== "null");
  return option ? resolveNode(option) : node;
}

function fill(node: SchemaNode, value: unknown): unknown {
  const { items, properties } = resolveNode(node);
  if (Array.isArray(value)) {
    return items ? value.map((entry) => fill(items, entry)) : value;
  }
  if (!isPlainObject(value) || !properties) {
    return value;
  }

  const out = { ...value };
  for (const [key, property] of Object.entries(properties)) {
    if ("default" in property) {
      out[key] = key in value ? fill(property, value[key]) : structuredClone(property.default);
    } else if (value[key] == null && resolveNode(property).properties) {
      // A required section: the forms need an object to bind to. Its own
      // required fields stay missing, so the backend still reports them.
      out[key] = fill(property, {});
    } else if (key in value) {
      out[key] = fill(property, value[key]);
    }
  }
  return out;
}

/**
 * Fill what `scenario` omits with the backend's own defaults, read from the
 * vendored schema. Values that are present, unknown keys included, are kept.
 */
export function fillScenarioDefaults(scenario: Record<string, unknown>): Record<string, unknown> {
  return fill(root, scenario) as Record<string, unknown>;
}
