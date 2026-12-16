
// Visit groups (by default; turned off with --no-visit-groups or --sin-ia): at the start of each session it picks a group according to its weight and puts
// its model in stormModel. The other scripts read it from there (markov_common.groovy) and use its
// start, transitions, status_transitions and think_time_ms. Thread variables:
//   stormGroups  weights and models of the groups (prepared once per thread)
//   stormGroup   number of the group of the current session
def groups = vars.getObject("stormGroups")
if (groups == null) {
    // First session of the thread: stormModel was empty and `model` is the embedded general model
    def data = new JsonSlurper().parseText(__GROUPS_JSON__)
    def models = data.groups.collect { part ->
        def groupModel = new LinkedHashMap(model)
        groupModel.putAll(part)
        groupModel
    }
    groups = [weights: data.weights, models: models]
    vars.putObject("stormGroups", groups)
}

double r = ThreadLocalRandom.current().nextDouble()
double acc = 0
int chosen = groups.weights.size() - 1
for (int i = 0; i < groups.weights.size(); i++) {
    acc += groups.weights[i] as double
    if (r < acc) {
        chosen = i
        break
    }
}
vars.put("stormGroup", String.valueOf(chosen))
vars.putObject("stormModel", groups.models[chosen])
