import unittest
import re
import os

class TestHtmlIntegrity(unittest.TestCase):

    def assert_generated_contains(self, generated_content, expected):
        if 'market-scanner-r2-loader-v1' in generated_content:
            self.assertIn(
                'market-scanner-portfolio-chat.daniel-dragomir.workers.dev/runtime/index.html',
                generated_content,
            )
            self.assertIn('document.write(html)', generated_content)
        else:
            self.assertIn(expected, generated_content)

    def test_portfolio_summary_values_fit_responsive_cards(self):
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(
            os.path.join(root, 'market_scanner.py'),
            'r', encoding='utf-8',
        ) as handle:
            scanner = handle.read()

        self.assertIn('container-type: inline-size;', scanner)
        self.assertIn('font-size: clamp(18px, 10cqi, 32px);', scanner)
        self.assertIn('font-variant-numeric: tabular-nums;', scanner)
        self.assertIn('white-space: nowrap;', scanner)

    def test_portfolio_chat_has_canonical_endpoint_fallback(self):
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(
            os.path.join(root, 'market_scanner.py'),
            'r', encoding='utf-8',
        ) as handle:
            scanner = handle.read()

        self.assertIn('DEFAULT_PORTFOLIO_CHAT_API_URL', scanner)
        self.assertIn(
            "'https://market-scanner-portfolio-chat.daniel-dragomir.workers.dev'",
            scanner,
        )
        self.assertIn("or DEFAULT_PORTFOLIO_CHAT_API_URL", scanner)

    def test_portfolio_chat_reuses_authenticated_dashboard_token(self):
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(
            os.path.join(root, 'market_scanner.py'),
            'r', encoding='utf-8',
        ) as handle:
            scanner = handle.read()

        self.assertIn('function portfolioChatAccessToken()', scanner)
        self.assertIn(
            "sessionStorage.getItem(\n                    "
            "'market-scanner-dashboard-access-v1'",
            scanner,
        )
        self.assertIn('accessToken: portfolioChatAccessToken()', scanner)

    def test_romanian_market_has_separate_hourly_update_without_bvb_api(self):
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(
            os.path.join(root, '.github', 'workflows', 'update_ro.yml'),
            'r',
            encoding='utf-8',
        ) as handle:
            workflow = handle.read()
        with open(
            os.path.join(root, 'update_ro.sh'),
            'r',
            encoding='utf-8',
        ) as handle:
            local_runner = handle.read()
        with open(
            os.path.join(root, 'market_scanner.py'),
            'r',
            encoding='utf-8',
        ) as handle:
            scanner = handle.read()

        self.assertIn("cron: '17 6-17 * * 1-5'", workflow)
        self.assertIn('Restore complete runtime state from R2', workflow)
        self.assertIn('python runtime_r2_store.py pull', workflow)
        self.assertIn('python market_scanner.py --mode ro', workflow)
        self.assertIn(
            'python runtime_r2_store.py push --publish-loader', workflow
        )
        self.assertGreaterEqual(
            workflow.count('SHADOW_R2_REQUIRED: "true"'), 2
        )
        self.assertIn('group: market-dashboard-writes', workflow)
        self.assertIn(
            'PORTFOLIO_ORDER_CACHE_PASSWORD: ${{ secrets.PORTFOLIO_PASSWORD }}',
            workflow,
        )
        self.assertIn('bvb_daily_cache.csv', workflow)
        self.assertIn('market_scanner.py --mode ro', local_runner)
        self.assertIn(
            "'all', 'portfolio', 'watchlist', 'ro', 'international'",
            scanner,
        )
        self.assertNotIn('BVB_API_KEY', workflow)
        self.assertNotIn('BVB_USERNAME', workflow)

    def test_market_update_flows_are_separated(self):
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(
            os.path.join(root, 'update_international.sh'),
            'r', encoding='utf-8',
        ) as handle:
            international = handle.read()
        with open(
            os.path.join(root, 'market_scanner.py'),
            'r', encoding='utf-8',
        ) as handle:
            scanner = handle.read()
        self.assertIn('--mode international', international)
        self.assertIn('update_portfolio_positions_only', scanner)
        self.assertIn("args.mode not in {'portfolio', 'html-only'}", scanner)
        self.assertIn("'TVBETETF.RO'", scanner)
        self.assertIn('sync_research_instruments=True', scanner)
        self.assertIn(
            "args.mode == 'portfolio' and cached_swing_data is None",
            scanner,
        )
        self.assertIn('if not is_bvb_position:', scanner)

    def test_push_uses_fast_pages_deploy_without_rerunning_scanner(self):
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(
            os.path.join(root, '.github', 'workflows', 'update_dashboard.yml'),
            'r', encoding='utf-8',
        ) as handle:
            dashboard_workflow = handle.read()
        with open(
            os.path.join(root, '.github', 'workflows', 'update_ro.yml'),
            'r', encoding='utf-8',
        ) as handle:
            ro_workflow = handle.read()

        self.assertIn("group: market-dashboard-writes", dashboard_workflow)
        self.assertIn(
            "if: ${{ github.event_name != 'push' && ",
            dashboard_workflow,
        )
        self.assertIn('python market_scanner.py --mode $MODE', dashboard_workflow)
        self.assertIn('git add -u', dashboard_workflow)
        self.assertIn('git add -u', ro_workflow)
        self.assertNotIn(
            'Auto-update Romanian market [skip ci]', ro_workflow,
        )
    
    def test_volatility_calculator_ids(self):
        """
        Verify that all element IDs referenced in the Volatility Calculator JS
        actually exist in the HTML structure.
        """
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
            
        # Extract the Volatility Calculator HTML/JS section
        # We assume it starts around "Volatility Calculator" and ends around "</script>"
        # Using a broad search to ensure we catch the relevant parts
        
        # 1. Find all referenced IDs in JS: document.getElementById('xyz')
        # Regex captures the ID inside quote
        js_ref_pattern = re.compile(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)")
        references = set(js_ref_pattern.findall(content))
        
        # Filter references to only those that look like calculator IDs (res-, vol-, stop-, suggested-)
        calc_refs = {ref for ref in references if ref.startswith(('res-', 'vol-', 'stop-', 'suggested-'))}
        
        # 2. Find all defined IDs in HTML: id="xyz"
        html_id_pattern = re.compile(r'id=["\']([^"\']+)["\']')
        definitions = set(html_id_pattern.findall(content))
        
        # 3. Check for missing IDs
        missing = []
        for ref in calc_refs:
            if ref not in definitions:
                # Exclude dynamic IDs or other known exceptions if any
                missing.append(ref)
                
        # Assert no missing IDs
        self.assertEqual(missing, [], f"The following IDs are referenced in JS but not defined in HTML: {missing}")

    def test_js_logic_completeness(self):
        """
        Verify that critical JS variables are correctly populated.
        """
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        # Check that res-day is populated (was missing before)
        self.assertIn("getElementById('res-day').innerText", content, "JS should populate res-day")
        
        # Check that res-atr-pct is used instead of res-atr
        self.assertIn("getElementById('res-atr-pct')", content, "JS should use correct ID res-atr-pct")
        self.assertNotIn("getElementById('res-atr').innerText", content, "JS should NOT use incorrect ID res-atr")

    def test_market_indicators_open_detail_window_with_real_ohlc(self):
        """Indicatorii trebuie să păstreze tabelul și să deschidă detalii într-o filă nouă."""
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        self.assertIn("onclick=\"openIndicatorDetail('", content)
        self.assertIn("window.open('', '_blank')", content)
        self.assertIn("'ohlc': ohlc_data", content)
        self.assertIn("_download_market_indicator_history(data)", content)
        self.assertIn("fallback Yahoo", content)
        self.assertIn("'history': data_points[-60:]", content)
        self.assertIn("'history_dates': [x['date'] for x in history_db[name]][-60:]", content)
        self.assertIn("hasUsableIndicatorOhlc(detail.ohlc)", content)
        self.assertIn("candles.length < 5", content)
        self.assertIn("nonFlat.length / valid.length >= 0.2", content)
        self.assertIn("function drawCandles(canvas, candles, levels, currency, markers)", content)
        self.assertIn("function drawLineSeries(canvas, series, dates, levels, currency, markers)", content)
        self.assertIn("ctx.fillText(formatDetailNumber(value,currency),pad.left-8,py)", content)
        self.assertIn("formatRomanianDate(dates[index],false,true)", content)
        self.assertIn("formatRomanianDate(item.date,false,true)", content)
        self.assertIn("function formatRomanianDate(", content)
        self.assertIn("function bindDetailChartTooltip(canvas)", content)
        self.assertIn("function updateDetailChartTooltip(canvas, event)", content)
        self.assertIn(r"+'\\nDeschidere: '", content)
        self.assertNotIn(r"+'\nDeschidere: '", content)
        self.assertIn("Deschidere: '+formatDetailNumber(item.open", content)
        self.assertIn("Închidere: '+formatDetailNumber(item.close", content)
        self.assertIn('id="chartTooltip"', content)
        self.assertIn("Istoric zilnic real afișat liniar", content)
        self.assertIn("'NASDAQ', 'BVB'", content)
        self.assertIn("'BVB': 'TVBETETF", content)

    def test_watchlist_exposes_enhanced_options_and_portfolio_fit_details(self):
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        self.assertIn('<th>Options Score</th>', content)
        self.assertIn('<th>Cohortă Options</th>', content)
        self.assertIn('<th>Portfolio Fit</th>', content)
        self.assertIn('function renderEnhancedDetail(enhanced)', content)
        self.assertIn("<details class='panel enhanced-panel enhanced-details'>", content)
        self.assertIn("<summary class='enhanced-collapse-summary'>", content)
        self.assertNotIn("<details open class='panel enhanced-panel", content)
        self.assertIn('Options IBKR MCP', content)
        self.assertIn('Componentele scorului', content)
        self.assertIn('${renderEnhancedDetail(detail.enhanced)}', content)
        self.assertIn('<th style="color:#0f766e;">Technical Events</th>', content)
        self.assertIn('id="filter-technical-events"', content)
        self.assertIn('id="filter-technical-events-short"', content)
        self.assertIn('var rowTechnicalEvents = (data[15] || "").toUpperCase();', content)
        self.assertIn(
            'if (technicalEvents && !rowTechnicalEvents.includes(technicalEvents)) return false;',
            content,
        )
        self.assertIn(
            'if (technicalEventsShort && rowTechnicalEventsShort !== technicalEventsShort) return false;',
            content,
        )
        self.assertIn('function renderTechnicalEvents(technical)', content)
        self.assertIn('${renderTechnicalEvents(detail.technicalEvents)}', content)
        self.assertIn('<section class="overview-row">', content)
        self.assertIn("<details class='panel technical-panel'>", content)
        self.assertIn("<summary class='technical-compact-summary'>", content)
        self.assertIn("<div class='technical-summary'>", content)
        self.assertIn("<span class='technical-open-label'>", content)
        self.assertNotIn("<details open class='panel technical-panel'>", content)
        self.assertIn("var rowTrend = data[19]", content)
        self.assertIn("var rowStatus = data[24]", content)

    def test_portfolio_mini_chart_opens_encrypted_candlestick_details(self):
        """Doar mini-graficul portofoliului deschide istoricul mare, păstrat în payload-ul criptat."""
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        self.assertIn("onclick=\"openPortfolioDetail('", content)
        self.assertIn('"chart_details": portfolio_detail_data', content)
        self.assertIn('"buy_chart_details": buy_recommendation_detail_data', content)
        self.assertIn("'Chart_OHLC': chart_ohlc", content)
        self.assertIn("'Chart_History': chart_history", content)
        self.assertIn("portfolioDetailData = data.chart_details || {}", content)
        self.assertIn(
            "buyRecommendationDetailData = data.buy_chart_details || {}",
            content,
        )
        self.assertIn("function openPortfolioDetail(symbol)", content)
        self.assertIn("function openBuyRecommendationDetail(symbol, historyKey)", content)
        self.assertIn("openMarketDetailWindow(detail, symbol)", content)
        self.assertIn("if(event.key==='Escape'){event.preventDefault();window.close();}", content)
        self.assertIn('"Stop activ" if len(active_stops) == 1', content)
        self.assertIn("for price_column in ('Calculated_Stop', 'Stop_Price', 'Aux_Price')", content)
        self.assertIn('"label": "Stop propus"', content)
        self.assertIn('"label": "Target"', content)
        self.assertIn("quantity_label", content)
        self.assertIn('"color": "#2563eb"', content)
        self.assertIn("drawHorizontalLevels(ctx,width,pad,min,max,levels,currency)", content)
        self.assertIn("formatDetailNumber(value,currency)", content)
        self.assertIn("detail.currency", content)
        self.assertIn("Grafic zilnic${detail.currency?", content)
        self.assertIn("detailChartLayout(width, currency, levels.length > 0, false)", content)
        self.assertIn("ctx.setLineDash([7,5])", content)
        self.assertIn("function drawRecommendationMarkers(", content)
        self.assertIn("ctx.moveTo(x,y-9)", content)
        self.assertIn("detail.markers || []", content)
        self.assertIn("Recomandări de cumpărare marcate punctual", content)
        self.assertIn("_build_history_chart_candidates(", content)

    def test_active_order_mini_charts_prefer_their_own_account_details(self):
        """Detaliile contului au prioritate; fallback-ul nu împrumută alt portofoliu."""
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        self.assertIn("onclick=\"openOrderDetail(", content)
        self.assertIn("async function openOrderDetail(symbol, positionKey)", content)
        self.assertIn(
            "let baseDetail = portfolioDetailData[positionKey]",
            content,
        )
        self.assertIn("|| buyRecommendationDetailData[normalizedSymbol]", content)
        self.assertIn("|| (!positionKey && portfolioDetailData[normalizedSymbol])", content)
        self.assertIn("baseDetail = details[normalizedSymbol]", content)
        self.assertIn("activeBuyOrderLevels[levelKey]", content)
        self.assertIn("(baseDetail.levels || []).concat(orderLevels)", content)
        self.assertIn(
            '"active_buy_order_levels": _build_active_buy_order_chart_levels(orders_df)',
            content,
        )
        self.assertIn("detail_symbol = str(m_symbol or symbol).upper()", content)
        self.assertIn("openOrderDetail(\\'{detail_symbol}\\', \\'{detail_key}\\')", content)

    def test_generated_chat_markdown_regexes_keep_newline_escapes(self):
        """Generatorul nu trebuie să transforme \\n în newline în regexurile JS."""
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        self.assertIn("const linePattern = /.*(?:\\\\n|$)/g;", content)
        self.assertIn("match[0].replace(/\\\\n$/, '').replace(/\\\\r$/, '')", content)

    def test_detail_charts_are_readable_on_mobile(self):
        """Graficul mobil folosește toată lățimea și mută etichetele nivelurilor sub canvas."""
        root = os.path.join(os.path.dirname(__file__), '..')
        for filename in ('market_scanner.py', 'index.html'):
            with self.subTest(filename=filename):
                with open(os.path.join(root, filename), 'r', encoding='utf-8') as f:
                    content = f.read()

                if filename == 'index.html' and 'market-scanner-r2-loader-v1' in content:
                    self.assert_generated_contains(content, 'const compact = width <= 640')
                    continue

                self.assertIn("const compact = width <= 640", content)
                self.assertIn("left: currency ? 62 : 48", content)
                self.assertIn("right: 10", content)
                self.assertIn("if (pad.compact)", content)
                self.assertIn("detailChartTickIndexes(candles.length,chartW)", content)
                self.assertIn("detailChartTickIndexes(series.length,chartW)", content)
                self.assertIn("Math.floor(chartWidth / 58)", content)
                self.assertIn("renderHorizontalLevelLegend(detail.levels || []", content)
                self.assertIn("class='level-legend'", content)
                self.assertIn(
                    "window.matchMedia('(max-width: 640px)').matches?22:66",
                    content,
                )

    def test_buy_now_web_push_uses_firebase_without_server_secret(self):
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(
            os.path.join(root, 'market_scanner.py'),
            'r',
            encoding='utf-8',
        ) as f:
            generator = f.read()
        with open(
            os.path.join(root, '.github', 'workflows', 'update_dashboard.yml'),
            'r',
            encoding='utf-8',
        ) as f:
            workflow = f.read()
        with open(
            os.path.join(
                root, 'push', 'firebase', 'firebase-messaging-sw.js'
            ),
            'r',
            encoding='utf-8',
        ) as f:
            worker = f.read()

        self.assertIn('send_new_buy_now_notifications(', generator)
        self.assertIn('FIREBASE_WEB_CONFIG', generator)
        self.assertIn('firebase-messaging-compat.js', generator)
        self.assertIn('Activează alertele BUY', generator)
        self.assertIn('Instalează pentru alerte BUY', generator)
        self.assertIn('messaging.getToken', generator)
        self.assertIn('messaging.deleteToken', generator)
        self.assertIn('marketScannerPortfolioAuthenticated', generator)
        self.assertIn('market-scanner:portfolio-authenticated', generator)
        self.assertNotIn('Copiază tokenul Firebase', generator)
        self.assertNotIn('copyFirebaseTokenButton', generator)
        self.assertIn('manifest.webmanifest', generator)
        self.assertIn('secrets.FIREBASE_SERVICE_ACCOUNT_JSON', workflow)
        self.assertIn('secrets.FIREBASE_REGISTRATION_TOKENS', workflow)
        self.assertIn('secrets.FIREBASE_WEB_CONFIG', workflow)
        self.assertIn('secrets.FIREBASE_VAPID_KEY', workflow)
        self.assertIn('Retry pending Firebase BUY alerts', workflow)
        self.assertIn(
            'python buy_now_push.py --retry-state dashboard_state.json',
            workflow,
        )
        self.assertIn('Send Firebase BUY push test', workflow)
        self.assertIn('update_mode:', workflow)
        self.assertIn('default: \'portfolio\'', workflow)
        self.assertIn('--test-symbol "$PUSH_TEST_SYMBOL"', workflow)
        self.assertIn(
            '--registration-token "$PUSH_TEST_REGISTRATION_TOKEN"',
            workflow,
        )
        self.assertNotIn('private_key', worker)
        with open(
            os.path.join(root, 'index.html'),
            'r',
            encoding='utf-8',
        ) as f:
            generated_dashboard = f.read()
        self.assertNotIn('FIREBASE_SERVICE_ACCOUNT_JSON', generated_dashboard)
        self.assertNotIn('private_key', generated_dashboard)

    def test_portfolio_ai_analysis_is_in_encrypted_payload(self):
        """Analiza nouă trebuie să rămână în spatele PIN-ului portofoliului."""
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        analysis_path = os.path.join(
            os.path.dirname(__file__), '..', 'market_scanner_analysis.py'
        )
        with open(analysis_path, 'r', encoding='utf-8') as f:
            analysis_content = f.read()
        workflow_path = os.path.join(
            os.path.dirname(__file__),
            '..',
            '.github',
            'workflows',
            'update_dashboard.yml',
        )
        with open(workflow_path, 'r', encoding='utf-8') as f:
            workflow = f.read()
        index_path = os.path.join(
            os.path.dirname(__file__), '..', 'index.html'
        )
        with open(index_path, 'r', encoding='utf-8') as f:
            generated_content = f.read()

        self.assertIn('id="portfolio-ai-container"', content)
        self.assertIn("portfolioAi.innerHTML = data.portfolio_ai_html || ''", content)
        self.assertIn('"portfolio_ai_html": portfolio_ai_html', content)
        self.assertIn('generate_portfolio_ai_analysis(', content)
        self.assertIn(
            "'tws_account.json', 'tws_account.enc.json', account_password",
            content,
        )
        self.assertIn('market_security.decrypt_from_js(', content)
        self.assertIn("with open('tws_account_risk.json', 'r'", content)
        self.assertIn("account_password = _orders_snapshot_password(password)", content)
        self.assertIn("_load_portable_account_snapshot(", content)
        self.assertIn("'tradeville_account.enc.json'", content)
        self.assertIn("'IBKR TWS + Tradeville WebSocket'", content)
        self.assertIn("ibkr_account['source'] = 'IBKR TWS'", content)
        self.assertIn("'IBKR' if len(raw_ibkr_accounts) == 1", content)
        self.assertIn("Solduri brute brokeri", analysis_content)
        self.assertIn("('NetLiquidation', 'Valoare totală / NAV')", analysis_content)
        self.assertIn("('TotalCashValue', 'Cash total')", analysis_content)
        self.assertIn("'broker': str(row.get('Broker', '')).strip()", analysis_content)
        self.assertIn("'Tradeville' if symbol.endswith('.RO') else 'IBKR'", analysis_content)
        self.assertIn("TVBETETF (proxy BET-TR)", analysis_content)
        self.assertIn("Ce fac piețele relevante", analysis_content)
        self.assertIn('account_data=tws_account_data', content)
        self.assertIn('portfolio_market_context = analysis.build_portfolio_market_context(', content)
        self.assertIn('market_context=portfolio_market_context', content)
        self.assertIn("full_state['broker_totals_history_enc']", content)
        self.assertIn('history_password = account_password or password', content)
        self.assertIn('_decrypt_broker_totals_history(', content)
        self.assertIn('market_security.encrypt_for_js(', content)
        self.assertNotIn('initBrokerTotalsMiniChart', content)
        self.assertIn("id='brokerTotalsHistoryButton'", analysis_content)
        self.assertIn('>Evoluție</button>', analysis_content)
        self.assertIn('openBrokerTotalsDetail', content)
        self.assertIn('parseIBKRNavHistory', content)
        self.assertIn('parseIBKRCashHistory', content)
        self.assertIn('parseTradevilleHistory', content)
        self.assertIn("label:'NAV Tradeville · '", content)
        self.assertIn("label:'NAV ajustat Tradeville · '", content)
        self.assertIn("label:'Cash Tradeville · '", content)
        self.assertIn("label:'Profit ajustat Tradeville · '", content)
        self.assertIn('data-range="mtd">MTD', content)
        self.assertIn('data-range="ytd">YTD', content)
        self.assertIn('data-range="1m">1L', content)
        self.assertIn('data-range="1y">1A', content)
        self.assertIn('const applyRange=range=>', content)
        self.assertIn("import ibkr_web_api", content)
        self.assertIn("ibkr_web_api.sync_account_snapshot()", content)
        self.assertLess(
            content.index('ib_tws_sync.fetch_active_orders('),
            content.index('IBKR Web API fallback:'),
        )
        self.assertIn(
            'ib_sync.sync_ibkr(allow_flex=not positions_synced)',
            content,
        )
        self.assertIn('sync_before_load=False', content)
        self.assertIn(
            'tws_account.enc.json tws_account_risk.json',
            workflow,
        )
        self.assertNotIn('git add tws_account.json', workflow)
        self.assertIn("label:'Valoare totală'", content)
        self.assertIn("label:'Cash total'", content)
        self.assertIn("label:'NAV IBKR'", content)
        self.assertIn("label:'Cash IBKR'", content)
        self.assertNotIn("label:'Valoare totală',data:series(history,'timestamp','net_liquidation',timestampKey),hidden:true", content)
        self.assertNotIn("label:'Cash total',data:series(history,'timestamp','total_cash',timestampKey),hidden:true", content)
        self.assertIn("label:'NAV IBKR',data:series(ibkrNavHistory,'date','nav',dateKey)", content)
        self.assertIn("label:'NAV IBKR',data:series(ibkrNavHistory,'date','nav',dateKey),borderColor:'#2563eb',backgroundColor:'rgba(37,99,235,.06)',borderWidth:2,pointRadius:0,pointHoverRadius:4,tension:.15,fill:false,spanGaps:true,hidden:true", content)
        self.assertIn("label:'Cash IBKR',data:series(ibkrCashHistory,'date','cash',dateKey),borderColor:'#15803d',backgroundColor:'rgba(21,128,61,.05)',borderWidth:2,borderDash:[7,5],pointRadius:0,pointHoverRadius:4,tension:.15,fill:false,spanGaps:true,hidden:true", content)
        self.assertIn("label:'NAV Tradeville · '+account,data:series(items,'date','nav',dateKey),borderColor:color,borderWidth:2,pointRadius:0,pointHoverRadius:4,tension:.15,fill:false,spanGaps:true,hidden:true", content)
        self.assertIn("label:'NAV ajustat Tradeville · '+account,data:series(items,'date','nav',dateKey),borderColor:'#9333ea',borderWidth:2,borderDash:[4,4],pointRadius:0,pointHoverRadius:4,tension:.15,fill:false,spanGaps:true,hidden:true", content)
        self.assertIn("label:'Cash Tradeville · '+account,data:series(items,'date','cash',dateKey),borderColor:'#0f766e',borderWidth:2,borderDash:[8,4],pointRadius:0,pointHoverRadius:4,tension:.15,fill:false,spanGaps:true,hidden:true", content)
        self.assertIn("label:'Profit ajustat Tradeville · '+account,data:series(items,'date','profit',dateKey),borderColor:'#ca8a04',borderWidth:2,pointRadius:0,pointHoverRadius:4,tension:.15,fill:false,spanGaps:true,yAxisID:'yProfit',hidden:true", content)
        self.assertIn(r"if(/^\\\\d{8}(?:\\\\.0+)?$/", content)
        self.assertIn(
            'history.map(item=>timestampKey(item.timestamp))',
            content,
        )
        self.assertIn(
            "series(history,'timestamp','net_liquidation',timestampKey)",
            content,
        )
        self.assertIn(
            "{dateStyle:'short',timeStyle:'short'}",
            content,
        )
        self.assertIn('spanGaps:true', content)
        self.assert_generated_contains(
            generated_content,
            'history.map(item=>timestampKey(item.timestamp))',
        )
        self.assertIn('window.close();', content)

    def test_dashboard_uses_one_global_authentication_gate(self):
        """Portofoliul nu mai cere o a doua parolă în runtime-ul protejat."""
        root = os.path.join(os.path.dirname(__file__), '..')
        with open(
            os.path.join(root, 'market_scanner.py'),
            'r',
            encoding='utf-8',
        ) as handle:
            content = handle.read()
        with open(
            os.path.join(root, 'index.html'),
            'r',
            encoding='utf-8',
        ) as handle:
            generated_content = handle.read()

        self.assertIn('market-scanner-r2-loader-v1', generated_content)
        self.assertIn('Introdu parola pentru a accesa întregul dashboard.', generated_content)
        self.assertNotIn('<script src="portfolio_auth.js"></script>', content)
        self.assertNotIn('CryptoJS', content)
        self.assertNotIn('id="portfolio-lock"', content)
        self.assertNotIn('id="pf-pass"', content)
        self.assertNotIn('unlockPortfolio', content)
        self.assertNotIn('PortfolioAuthPersistence', content)
        self.assertIn('const PORTFOLIO_DATA =', content)
        self.assertIn('renderPortfolio(PORTFOLIO_DATA)', content)
        self.assertIn('initializeProtectedDashboard()', content)
        self.assertIn('class="dashboard-logout"', content)
        self.assertIn('onclick="logoutDashboard()"', content)
        self.assertIn("market-scanner-dashboard-access-v1", content)
        self.assertIn("headers: {Authorization: 'Bearer ' + runtimeToken}", content)
        self.assertIn("localStorage.removeItem('market-scanner-dashboard-access-v1')", content)
        self.assertIn("sessionStorage.removeItem('market-scanner-dashboard-access-v1')", content)
        self.assertIn('no-cache, no-store, must-revalidate', content)

    def test_empty_order_tables_do_not_trigger_datatables_column_warning(self):
        """Rândurile cu colspan pentru liste goale nu trebuie trimise către DataTables."""
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        self.assertIn("const initPortfolioDataTable = function(selector)", content)
        self.assertIn("row.querySelector('[colspan], [rowspan]')", content)
        self.assertIn("row.children.length !== columnCount", content)
        self.assertIn("if (hasUnsupportedRow) return", content)
        self.assertIn("initPortfolioDataTable('#buying-orders-table')", content)
        self.assertIn("initPortfolioDataTable('#selling-orders-table')", content)
        self.assertIn("var table = $('#watchlist-table').DataTable({", content)
        self.assertIn('var wlTable = table;', content)
        self.assertNotIn(
            "$('#portfolio-table, #watchlist-table, #buying-orders-table, "
            "#selling-orders-table').DataTable(",
            content,
        )

    def test_chat_sse_regexes_survive_python_html_generation(self):
        """Escape-urile regex trebuie să rămână JavaScript, nu newline-uri."""
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as handle:
            content = handle.read()

        self.assertIn(r'buffer.split(/\\r?\\n\\r?\\n/)', content)
        self.assertIn(r'frame.split(/\\r?\\n/)', content)
        self.assertIn(r"dataLines.join('\\n')", content)

    def test_sparkline_initialization_skips_canvases_already_in_use(self):
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as handle:
            content = handle.read()

        self.assertGreaterEqual(
            content.count("typeof Chart.getChart === 'function'"),
            2,
        )
        self.assertGreaterEqual(content.count('Chart.getChart(ctx)'), 2)

    def test_buy_orders_are_last_and_followed_by_market_recommendations(self):
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        analysis_path = os.path.join(
            os.path.dirname(__file__), '..', 'market_scanner_analysis.py'
        )
        with open(analysis_path, 'r', encoding='utf-8') as f:
            analysis_content = f.read()
        index_path = os.path.join(
            os.path.dirname(__file__), '..', 'index.html'
        )
        with open(index_path, 'r', encoding='utf-8') as f:
            generated_content = f.read()

        self.assertNotIn(
            'Auto-generated by Antigravity Market Scanner', content
        )
        self.assertNotIn(
            'Auto-generated by Antigravity Market Scanner',
            analysis_content,
        )
        self.assertNotIn(
            'Auto-generated by Antigravity Market Scanner',
            generated_content,
        )
        sell_title = 'Ordine Active de Vânzare (IBKR / Tradeville)'
        buy_title = 'Ordine Active de Cumpărare (IBKR / Tradeville)'
        recommendation_container = 'id="buy-recommendations-container"'
        self.assertLess(content.index(sell_title), content.index(buy_title))
        self.assertLess(content.index(buy_title), content.index(recommendation_container))
        self.assertIn("consensus in {'buy', 'strong buy'}", content)
        self.assertIn("float(item.get('RR_Ratio') or 0) >= 3", content)
        self.assertIn('EXTERNAL_RESEARCH_MIN_RR = 1.8', content)
        self.assertIn('BUY_FINALIST_TTL_HOURS = 1.0', content)
        self.assertIn('Apartenența la watchlist nu mai blochează cercetarea', content)
        self.assertIn("'TLV.RO', 'SNP.RO', 'SNG.RO', 'H2O.RO'", content)
        self.assertIn("'entry_eur': _buy_candidate_entry_eur(item)", content)
        self.assertIn('_buy_candidate_execution_values(', content)
        self.assertIn("'execution_currency': currency", content)
        self.assertIn("'entry_native': to_native(_buy_candidate_entry_eur(item))", content)
        self.assertIn("'decision': item.get('Decision')", content)
        self.assertIn("'data_fresh': bool(", content)
        self.assertIn("'external_min_rr': item.get('External_Min_RR')", content)
        self.assertIn('render_buy_recommendations_html(', analysis_content)
        self.assertIn('BUY + consensus Buy/Strong Buy + R:R ≥ 3', analysis_content)
        self.assertIn('nu afirma că lipsesc semnalul BUY sau nivelul de intrare', analysis_content)
        self.assertIn('Scannerul confirmă BUY, consensus', analysis_content)
        self.assertIn('external_min_rr (în prezent 1,8)', analysis_content)
        self.assertIn('nu inventa un consens', analysis_content)
        self.assertIn('Acțiunile SUA se discută în USD, cele BVB în RON', analysis_content)
        self.assertIn('Moneda ordinului:', analysis_content)
        self.assertIn('📈 Grafic mare OHLC', analysis_content)
        self.assertIn(
            'openBuyRecommendationDetail(this.dataset.symbol)',
            analysis_content,
        )
        self.assertIn('_format_execution_money(', analysis_content)
        self.assertIn('<b>Validarea nivelurilor:</b>', analysis_content)
        self.assertIn('universul local este cercetat separat de watchlist', analysis_content)
        self.assertIn('sumă orientativă pentru cumpărare acum', analysis_content)
        self.assertIn('buget pentru ordin condiționat la trigger', analysis_content)
        self.assertIn("['IBKR', 'Tradeville']", content)
        self.assertIn('sizing_by_broker', analysis_content)
        self.assertIn('update_buy_recommendation_history(', content)
        self.assertIn(
            'update_buy_recommendation_history_from_cache(', content
        )
        self.assertIn('Istoric recomandări executabile', analysis_content)
        self.assertIn(
            'const BUY_RECOMMENDATION_HISTORY_DISPLAY_LIMIT = 50;',
            content,
        )
        self.assertIn(
            'function limitBuyRecommendationHistoryDisplay(container)',
            content,
        )
        self.assertIn(
            'limitBuyRecommendationHistoryDisplay(buyRecommendations)',
            content,
        )
        self.assert_generated_contains(
            generated_content,
            'const BUY_RECOMMENDATION_HISTORY_DISPLAY_LIMIT = 50;',
        )
        self.assertIn('📈 Grafic OHLC · marcaj', analysis_content)
        self.assertIn('_buy_recommendation_marker_labels(', analysis_content)
        self.assertIn('_size_buy_candidates(', analysis_content)
        self.assertIn("economic_calendar și piața poziției", analysis_content)
        self.assertIn("<b>Calendar:</b>", analysis_content)
        self.assertIn(
            "'economic_calendar': snapshot.get('economic_calendar', [])",
            analysis_content,
        )

    def test_portfolio_summary_contains_buy_orders_and_monthly_pl_cards(self):
        file_path = os.path.join(
            os.path.dirname(__file__), '..', 'market_scanner.py'
        )
        with open(file_path, 'r', encoding='utf-8') as handle:
            content = handle.read()
        self.assertIn('<h3>Ordine cumpărare</h3>', content)
        self.assertIn('<h3>P/L luna curentă</h3>', content)
        self.assertIn('_active_buy_orders_total_eur(', content)
        self.assertIn('_current_month_portfolio_change(', content)

    def test_watchlist_mini_chart_opens_detail_window(self):
        """Mini-graficul watchlistului deschide aceeași fereastră OHLC, fără a schimba click-ul simbolului."""
        file_path = os.path.join(os.path.dirname(__file__), '..', 'market_scanner.py')
        with open(file_path, 'r', encoding='utf-8') as f:
            content = f.read()

        self.assertIn("onclick=\"openWatchlistDetail('", content)
        self.assertIn("'Chart_OHLC': watch_chart_ohlc", content)
        self.assertIn("'Chart_History': watch_chart_history", content)
        self.assertIn("let watchlistDetailData = {{}}", content)
        self.assertIn("async function openWatchlistDetail(symbol)", content)
        self.assertIn("ensureWatchlistDetailsLoaded()", content)
        self.assertIn("watchlistDetailEndpoint,", content)
        self.assertIn("cache: 'no-store'", content)
        self.assertIn("headers: {Authorization: 'Bearer ' + runtimeToken}", content)
        self.assertIn("/runtime/watchlist_details.json", content)
        self.assertIn("openMarketDetailWindow(details[symbol], symbol)", content)
        self.assertIn("_write_runtime_json('watchlist_details.json'", content)
        self.assertIn("detail.kind === 'watchlist'", content)
        self.assertIn("'label': 'Stop recomandat'", content)
        self.assertIn("'levels': watchlist_levels", content)
        self.assertIn("_chart_detail_native_payload(", content)
        self.assertIn("'currency': native_detail['currency']", content)
        self.assertIn("'Smart_Entry_EUR': round(s_entry * rate, 4)", content)
        self.assertIn("row.get('Decision') == 'BUY'", content)
        self.assertIn("'label': f'Entry recomandat · {entry_type}'", content)
        self.assertIn("and spark_data[-2] != 0", content)

if __name__ == '__main__':
    unittest.main()
