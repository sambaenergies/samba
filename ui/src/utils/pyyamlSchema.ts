import {
  boolYaml11Tag,
  floatYaml11Tag,
  intYaml11Tag,
  NOT_RESOLVED,
  timestampTag,
  YAML11_SCHEMA,
  type ScalarTagDefinition,
} from "js-yaml";

/** `tag`, with untagged values limited to the ones `pattern` matches. */
function limitTo<T>(tag: ScalarTagDefinition<T>, pattern: RegExp): ScalarTagDefinition<T> {
  return {
    ...tag,
    resolve: (source, isExplicit, tagName) =>
      isExplicit || pattern.test(source) ? tag.resolve(source, isExplicit, tagName) : NOT_RESOLVED,
  };
}

/**
 * YAML 1.1 as the backend's loader (PyYAML `safe_load`) reads it. js-yaml's own
 * YAML 1.1 schema takes more words for booleans and numbers (`y`, `08:00`), so
 * the patterns here are the ones in PyYAML's resolver.py.
 *
 * Unquoted dates differ on purpose: PyYAML makes them date objects, which no
 * scenario field accepts. Here they stay the text the file has.
 */
export const PYYAML_SCHEMA = YAML11_SCHEMA.withTags(
  limitTo(boolYaml11Tag, /^(?:yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE|on|On|ON|off|Off|OFF)$/),
  limitTo(
    intYaml11Tag,
    /^(?:[-+]?0b[01_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+)$/,
  ),
  limitTo(
    floatYaml11Tag,
    /^(?:[-+]?[0-9][0-9_]*\.[0-9_]*(?:[eE][-+][0-9]+)?|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$/,
  ),
  { ...timestampTag, implicit: false, resolve: (source: string) => source },
);
