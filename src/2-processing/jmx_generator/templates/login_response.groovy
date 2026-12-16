
// Login: saves the id the app returns ({"sessionId": "abc123", ...});
// the header of every request of this session uses it (variable stormSessionId)
vars.put("stormSessionId", "")
if (prev.isSuccessful()) {
    try {
        def response = new JsonSlurper().parseText(prev.getResponseDataAsString())
        if (response instanceof Map && response[model.session.id_field] != null) {
            vars.put("stormSessionId", String.valueOf(response[model.session.id_field]))
        }
    } catch (Exception ignored) {
        // response that is not JSON: no session (the requests will fail, as in the real app)
    }
}
