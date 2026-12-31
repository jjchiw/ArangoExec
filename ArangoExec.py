import sublime, sublime_plugin, http.client, socket, types, threading, time, json, base64

class Options:
    def __init__(self, name):
        self.name     = name
        connections   = sublime.load_settings("ArangoExec.sublime-settings").get('connections')
        self.host     = connections[self.name]['host']
        self.port     = connections[self.name]['port']
        self.username = connections[self.name]['username']
        self.password = connections[self.name]['password']
        self.database = connections[self.name]['database']
        if 'service' in connections[self.name]:
            self.service  = connections[self.name]['service']

    def __str__(self):
        return self.name

    @staticmethod
    def list():
        connections = sublime.load_settings("ArangoExec.sublime-settings").get('connections')
        if not connections:
            sublime.status_message("ArangoExec: add a connection in Preferences > Package Settings > ArangoExec")
            return []
        return sorted(connections)

class Command():

    FILE_TYPE_HTML = "html"
    FILE_TYPE_JSON = "json"
    FILE_TYPE_XML = "xml"
    MAX_BYTES_BUFFER_SIZE = 8192
    HTML_CHARSET_HEADER = "CHARSET"
    htmlCharset = "utf-8"
    httpContentTypes = [FILE_TYPE_HTML, FILE_TYPE_JSON, FILE_TYPE_XML]

    def __init__(self):
        # window id -> number of its latest request, used to drop superseded results
        # only read and written on the UI thread (_executeAsync and the set_timeout callback), no lock needed
        self.latestRequests = {}
        self.requestCounter = 0
        # number of the latest collections refresh, same rule: UI thread only
        self.collectionsGeneration = 0

    def explain(self, window, queries):
        requestObjects = [{ 'query' : query } for query in queries]
        urlPart = "/_api/explain"
        self._executeAsync(window, requestObjects, urlPart)

    def execute(self, window, queries):
        requestObjects = [{ 'query' : query, 'count' : True, 'batchSize' :100 } for query in queries]
        urlPart = "/_api/cursor"
        self._executeAsync(window, requestObjects, urlPart)

    def _currentOptions(self):
        global selectedIndexOptions

        if selectedIndexOptions == -1 :
            selectedIndexOptions = 0

        names = Options.list()
        if not names:
            return None
        if selectedIndexOptions >= len(names):
            sublime.status_message("ArangoExec: connections changed, please select a connection again")
            return None
        options = Options(names[selectedIndexOptions])
        # read on the UI thread, the request threads make no Sublime API calls
        options.timeout = sublime.load_settings("ArangoExec.sublime-settings").get('timeout', 500)
        return options

    def _executeAsync(self, window, requestObjects, urlPart):
        # pick the connection now, the user may switch it while the request waits
        options = self._currentOptions()
        if options is None:
            return
        # on the UI thread: clear the panel and show the loading message
        self._clearConsole(window)
        self.requestCounter += 1
        requestNumber = self.requestCounter
        self.latestRequests[window.id()] = requestNumber

        def showResult(respBodyTexts):
            # on the UI thread: a newer query in this window owns the panel now
            if self.latestRequests.get(window.id()) != requestNumber:
                print("ArangoExec: ignoring the result of a superseded query")
                return
            self._showToConsole(window, respBodyTexts)

        def request():
            # on its own thread: the (possibly slow) HTTP requests, no Sublime API calls
            # one after the other in selection order, a query may depend on the previous one
            respBodyTexts = [self._execute(options, requestObject, urlPart) for requestObject in requestObjects]
            # back on the UI thread to update the panel
            sublime.set_timeout(lambda: showResult(respBodyTexts), 0)

        # a thread per command: Sublime's async worker is shared by all plugins, a slow request would block it
        threading.Thread(target=request, daemon=True).start()

    def fillDatabaseCollections(self):
        global collections
        # on the UI thread: the names of the previous connection are stale now
        collections = []
        self.collectionsGeneration += 1
        generation = self.collectionsGeneration
        options = self._currentOptions()
        if options is None:
            return

        def publish(names):
            global collections
            # on the UI thread: a newer refresh owns the names now
            if generation != self.collectionsGeneration:
                print("ArangoExec: ignoring the collection names of a superseded refresh")
                return
            collections = names

        def fetch():
            # on its own thread: HTTP only, no Sublime API calls
            names = self._fetchCollections(options)
            sublime.set_timeout(lambda: publish(names), 0)

        threading.Thread(target=fetch, daemon=True).start()

    def _fetchCollections(self, options):
        query = "for e in Collections() filter SUBSTRING(e.name, 0, 1) != '_' return e.name"
        requestObject = { 'query' : query, 'count' : True, 'batchSize' :100 }
        urlPart = "/_api/cursor"
        respBodyText = self._execute(options, requestObject, urlPart)

        names = []
        try:
            obj = json.loads(respBodyText)
        except (TypeError, ValueError):
            obj = None

        if not isinstance(obj, dict) or 'result' not in obj:
            print("ArangoExec: could not load the collection names")
            return names

        for collectionName in obj['result']:
            names.append((collectionName, collectionName))
        return names

    def _showToConsole(self, window, respBodyTexts):
        prettyRespBodyTexts = [self._prettyRespBodyText(respBodyText) for respBodyText in respBodyTexts]
        if len(prettyRespBodyTexts) == 1:
            text = prettyRespBodyTexts[0]
        else:
            # a header per query, a blank line between them
            total = len(prettyRespBodyTexts)
            text = "\n\n".join("// query %d of %d\n%s" % (i + 1, total, pretty)
                               for i, pretty in enumerate(prettyRespBodyTexts))

        self._setConsole(window, text)

    def _prettyRespBodyText(self, respBodyText):
        if respBodyText is None:
            prettyRespBodyText = "ArangoExec: the request failed, see the Sublime console (View > Show Console)."
        else:
            try:
                obj = json.loads(respBodyText)
                prettyRespBodyText = json.dumps(obj,
                                          indent = 2,
                                          ensure_ascii = False,
                                          sort_keys = False,
                                          separators = (',', ': '))
            except ValueError:
                # not JSON (e.g. an HTML error page from a proxy), show it as it is
                prettyRespBodyText = respBodyText

        return prettyRespBodyText

    def _setJsonSyntax(self, panel):
        # the JSON syntax file lives in different places on ST3 and ST4
        for fileName in ("JSON.sublime-syntax", "JSON.tmLanguage"):
            resources = sublime.find_resources(fileName)
            if resources:
                panel.set_syntax_file(resources[0])
                return

    def _clearConsole(self, window):
        self._setConsole(window, 'loading...')

    def _setConsole(self, window, text):
        # replaces whatever the output panel shows with text
        if hasattr(window, "create_output_panel"):
            panel = window.create_output_panel("arango_panel_output")
        else:
            panel = window.get_output_panel("arango_panel_output")
        panel.set_read_only(False)
        # the panel may keep its old content, so clear it explicitly
        panel.run_command("select_all")
        panel.run_command("right_delete")
        self._setJsonSyntax(panel)
        panel.run_command('append', {'characters': text})
        panel.set_read_only(True)
        window.run_command("show_panel", {"panel": "output.arango_panel_output"})

    def _execute(self, options, requestObject, urlPart):
        host = options.host
        port = options.port
        timeoutValue = options.timeout
        request_page = "/_db/"+ options.database + urlPart
        requestPOSTBody = json.dumps(requestObject)
        requestType = "POST"
        requestHeaders = {}
        # HTTP basic auth, skipped when no username is configured
        if options.username:
            credentials = "%s:%s" % (options.username, options.password or "")
            requestHeaders["Authorization"] = "Basic " + base64.b64encode(credentials.encode("utf-8")).decode("ascii")

        try:
            # if not(useProxy):
                #if httpProtocol == self.HTTP_URL:
            conn = http.client.HTTPConnection(host, port, timeout=timeoutValue)
                # else:
                #     if len(clientSSLCertificateFile) > 0 or len(clientSSLKeyFile) > 0:
                #         print "Using client SSL certificate: ", clientSSLCertificateFile
                #         print "Using client SSL key file: ", clientSSLKeyFile
                #         conn = httplib.HTTPSConnection(
                #             url, port, timeout=timeoutValue, cert_file=clientSSLCertificateFile, key_file=clientSSLKeyFile)
                #     else:
                #         conn = httplib.HTTPSConnection(url, port, timeout=timeoutValue)

            conn.request(requestType, request_page, requestPOSTBody, requestHeaders)

            # else:
            #     print "Using proxy: ", proxyURL + ":" + str(proxyPort)
            #     conn = httplib.HTTPConnection(proxyURL, proxyPort, timeout=timeoutValue)
            #     conn.request(requestType, httpProtocol + url + request_page, requestPOSTBody)

            startReqTime = time.time()
            resp = conn.getresponse()
            endReqTime = time.time()

            startDownloadTime = time.time()
            (respHeaderText, respBodyText, fileType) = self.getParsedResponse(resp)
            endDownloadTime = time.time()

            latencyTimeMilisec = int((endReqTime - startReqTime) * 1000)
            downloadTimeMilisec = int((endDownloadTime - startDownloadTime) * 1000)

            #respText = self.getResponseTextForPresentation(respHeaderText, respBodyText, latencyTimeMilisec, downloadTimeMilisec)
            
            conn.close()

            return respBodyText

        except (socket.error, http.client.HTTPException, socket.timeout) as e:
            print("ArangoExec: request to %s:%s failed: %s" % (host, port, e))
        except AttributeError as e:
            print("ArangoExec: request to %s:%s failed: %s" % (host, port, e))
            print("HTTPS not supported by your Python version")

        return None

    def getParsedResponse(self, resp):
        fileType = self.FILE_TYPE_HTML
        resp_status = "%d " % resp.status + resp.reason + "\n"
        respHeaderText = resp_status

        for header in resp.getheaders():
            respHeaderText += header[0] + ":" + header[1] + "\n"

            # get resp. file type (html, json and xml supported). fallback to html
            if header[0] == "content-type":
                fileType = self.getFileTypeFromContentType(header[1])

        respBodyText = ""
        self.contentLenght = int(resp.getheader("content-length", 0))

        # download a 8KB buffer at a time
        respBody = resp.read(self.MAX_BYTES_BUFFER_SIZE)
        numDownloaded = len(respBody)
        self.totalBytesDownloaded = numDownloaded
        while numDownloaded == self.MAX_BYTES_BUFFER_SIZE:
            data = resp.read(self.MAX_BYTES_BUFFER_SIZE)
            respBody += data
            numDownloaded = len(data)
            self.totalBytesDownloaded += numDownloaded

        respBodyText += respBody.decode(self.htmlCharset, "replace")

        return (respHeaderText, respBodyText, fileType)

    def getFileTypeFromContentType(self, contentType):
        fileType = self.FILE_TYPE_HTML
        contentType = contentType.lower()

        print ("File type: ", contentType)

        for cType in self.httpContentTypes:
            if cType in contentType:
                fileType = cType

        return fileType

    def getResponseTextForPresentation(self, respHeaderText, respBodyText, latencyTimeMilisec, downloadTimeMilisec):
        return respHeaderText + "\n" + "Latency: " + str(latencyTimeMilisec) + "ms" + "\n" + "Download time:" + str(downloadTimeMilisec) + "ms" + "\n\n\n" + respBodyText

def arangoChangeConnection(index):
    global selectedIndexOptions, command
    # the quick panel reports -1 when it is cancelled
    if index == -1:
        return
    names = Options.list()
    if not names or index >= len(names):
        return
    selectedIndexOptions = index
    sublime.status_message(' ArangoExec: switched to %s' % names[index])
    command.fillDatabaseCollections()


def selectedQueries(view):
    queries = []
    for region in view.sel():
        # If no selection, use the entire file as the selection
        if region.empty() :
            queries.append(view.substr(sublime.Region(0, view.size())))
        else:
            queries.append(view.substr(sublime.Region(region.a, region.b)))
    return queries

class arangoListConnection(sublime_plugin.TextCommand):
    def run(self, edit):
        names = Options.list()
        if names:
            sublime.active_window().show_quick_panel(names, arangoChangeConnection)

class ArangoExplainCommand(sublime_plugin.TextCommand):

    def run(self, edit):
        global command
        # keep the window the command was run from, the user may switch windows meanwhile
        window = self.view.window() or sublime.active_window()
        command.explain(window, selectedQueries(self.view))

class ArangoExecCommand(sublime_plugin.TextCommand):

    def run(self, edit):
        global command
        # keep the window the command was run from, the user may switch windows meanwhile
        window = self.view.window() or sublime.active_window()
        command.execute(window, selectedQueries(self.view))

class ArangoAutoComplete(sublime_plugin.EventListener):
    def on_query_completions(self, view, prefix, locations):
        global collections
        syntax = view.settings().get('syntax')
        if not syntax == "Packages/ArangoExec/Aql.tmLanguage":
            return []

        return collections

selectedIndexOptions = -1
collections = []
command = Command()