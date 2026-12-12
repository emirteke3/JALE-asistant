import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  runApp(const JaleAndroidApp());
}

class JaleAndroidApp extends StatelessWidget {
  const JaleAndroidApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'JALE // MARK II Mobil',
      debugShowCheckedModeBanner: false,
      theme: ThemeData.dark().copyWith(
        scaffoldBackgroundColor: const Color(0xFF01060D),
        colorScheme: const ColorScheme.dark(
          primary: Color(0xFF3FB8FF),
          secondary: Color(0xFF5DFFB0),
          error: Color(0xFFFF5D5D),
          surface: Color(0xFF081626),
        ),
        appBarTheme: const AppBarTheme(
          backgroundColor: Color(0xFF06111D),
          foregroundColor: Color(0xFFC8F1FF),
          elevation: 0,
        ),
        cardColor: const Color(0xFF0A1A2C),
      ),
      home: const JaleHomePage(),
    );
  }
}

class JaleHomePage extends StatefulWidget {
  const JaleHomePage({super.key});

  @override
  State<JaleHomePage> createState() => _JaleHomePageState();
}

class _JaleHomePageState extends State<JaleHomePage> {
  int _tabIndex = 0;
  String _serverUrl = 'http://192.168.1.100:8766';
  String _pairCode = 'JALE-9026';

  bool _connected = false;
  String _statusText = 'Bağlantı bekleniyor...';
  String _jaleState = 'IDLE';
  Map<String, dynamic> _telemetry = {};
  List<dynamic> _logs = [];

  Map<String, dynamic>? _pharmacyData;
  bool _pharmacyLoading = false;

  List<dynamic> _clipboardItems = [];
  List<dynamic> _newsItems = [];
  String _newsCat = 'gundem';
  Map<String, dynamic>? _radarData;

  final TextEditingController _cmdCtrl = TextEditingController();
  final TextEditingController _clipCtrl = TextEditingController();
  Timer? _pollTimer;

  @override
  void initState() {
    super.initState();
    _loadSettingsAndStart();
  }

  @override
  void dispose() {
    _pollTimer?.cancel();
    _cmdCtrl.dispose();
    _clipCtrl.dispose();
    super.dispose();
  }

  Future<void> _loadSettingsAndStart() async {
    final prefs = await SharedPreferences.getInstance();
    setState(() {
      _serverUrl = prefs.getString('jale_url') ?? _serverUrl;
      _pairCode = prefs.getString('jale_code') ?? _pairCode;
    });
    await _syncAll();
    _pollTimer = Timer.periodic(const Duration(seconds: 2), (_) => _pollState());
  }

  Map<String, String> get _headers => {
        'Content-Type': 'application/json',
        'X-JALE-Token': _pairCode.trim(),
      };

  String _cleanUrl(String path) {
    final base = _serverUrl.trim().replaceAll(RegExp(r'/+$'), '');
    return '$base$path';
  }

  Future<void> _syncAll() async {
    await Future.wait([
      _pollState(),
      _loadPharmacies(false),
      _loadClipboard(),
      _loadNews(_newsCat),
      _loadRadar(),
    ]);
  }

  Future<void> _pollState() async {
    try {
      final res = await http
          .get(Uri.parse(_cleanUrl('/api/mobile/state')), headers: _headers)
          .timeout(const Duration(seconds: 3));
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        if (!mounted) return;
        setState(() {
          _connected = true;
          _jaleState = (data['state'] ?? 'IDLE').toString();
          _telemetry = (data['telemetry'] as Map<String, dynamic>?) ?? {};
          _logs = (data['logs'] as List<dynamic>?) ?? [];
          _statusText = 'Bağlı • $_jaleState';
        });
      } else if (res.statusCode == 401) {
        if (!mounted) return;
        setState(() {
          _connected = false;
          _statusText = 'Eşleştirme kodu hatalı (401)';
        });
      }
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _connected = false;
        _statusText = 'PC erişilemiyor (Aynı Wi-Fi?)';
      });
    }
  }

  Future<void> _sendCommand(String text) async {
    final clean = text.trim();
    if (clean.isEmpty) return;
    _cmdCtrl.clear();
    try {
      final res = await http
          .post(
            Uri.parse(_cleanUrl('/api/mobile/command')),
            headers: _headers,
            body: jsonEncode({'text': clean}),
          )
          .timeout(const Duration(seconds: 5));
      if (res.statusCode == 202) {
        _showSnack('Komut PC\'ye iletildi: $clean');
        await _pollState();
      } else {
        _showSnack('Gönderim hatası (${res.statusCode})');
      }
    } catch (_) {
      _showSnack('PC bağlantısı kurulamadı.');
    }
  }

  Future<void> _sendAction(String action) async {
    try {
      await http
          .post(
            Uri.parse(_cleanUrl('/api/mobile/action')),
            headers: _headers,
            body: jsonEncode({'action': action}),
          )
          .timeout(const Duration(seconds: 4));
      await _pollState();
    } catch (_) {
      _showSnack('Eylem gönderilemedi.');
    }
  }

  Future<void> _loadPharmacies(bool force) async {
    setState(() => _pharmacyLoading = true);
    try {
      final res = await http
          .get(
            Uri.parse(_cleanUrl('/api/mobile/pharmacy?refresh=${force ? 1 : 0}')),
            headers: _headers,
          )
          .timeout(const Duration(seconds: 10));
      if (res.statusCode == 200 && mounted) {
        setState(() {
          _pharmacyData = jsonDecode(res.body) as Map<String, dynamic>;
        });
      }
    } catch (_) {
    } finally {
      if (mounted) setState(() => _pharmacyLoading = false);
    }
  }

  Future<void> _loadClipboard() async {
    try {
      final res = await http
          .get(Uri.parse(_cleanUrl('/api/mobile/clipboard')), headers: _headers)
          .timeout(const Duration(seconds: 4));
      if (res.statusCode == 200 && mounted) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        setState(() {
          _clipboardItems = (data['items'] as List<dynamic>?) ?? [];
        });
      }
    } catch (_) {}
  }

  Future<void> _pushClipboard() async {
    final text = _clipCtrl.text.trim();
    if (text.isEmpty) return;
    try {
      final res = await http
          .post(
            Uri.parse(_cleanUrl('/api/mobile/clipboard')),
            headers: _headers,
            body: jsonEncode({'text': text, 'source': 'Android'}),
          )
          .timeout(const Duration(seconds: 4));
      if (res.statusCode == 200) {
        _clipCtrl.clear();
        _showSnack('PC panosuna aktarıldı.');
        await _loadClipboard();
      }
    } catch (_) {
      _showSnack('Pano gönderilemedi.');
    }
  }

  Future<void> _loadNews(String cat) async {
    _newsCat = cat;
    try {
      final res = await http
          .get(Uri.parse(_cleanUrl('/api/mobile/news?category=$cat')), headers: _headers)
          .timeout(const Duration(seconds: 6));
      if (res.statusCode == 200 && mounted) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        setState(() {
          _newsItems = (data['haberler'] as List<dynamic>?) ?? [];
        });
      }
    } catch (_) {}
  }

  Future<void> _loadRadar() async {
    try {
      final res = await http
          .get(Uri.parse(_cleanUrl('/api/mobile/radar')), headers: _headers)
          .timeout(const Duration(seconds: 6));
      if (res.statusCode == 200 && mounted) {
        setState(() {
          _radarData = jsonDecode(res.body) as Map<String, dynamic>;
        });
      }
    } catch (_) {}
  }

  void _showSnack(String msg) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(msg), duration: const Duration(seconds: 2)),
    );
  }

  Future<void> _openSettingsDialog() async {
    final urlCtrl = TextEditingController(text: _serverUrl);
    final codeCtrl = TextEditingController(text: _pairCode);
    await showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: const Color(0xFF0A1A2C),
        title: const Text('PC Eşleştirme Ayarları'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            TextField(
              controller: urlCtrl,
              decoration: const InputDecoration(
                labelText: 'PC Adresi (HUD sağ alttaki adres)',
                hintText: 'http://192.168.1.100:8766',
              ),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: codeCtrl,
              decoration: const InputDecoration(
                labelText: 'Eşleştirme Kodu',
                hintText: 'JALE-9026',
              ),
            ),
          ],
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('İptal')),
          ElevatedButton(
            onPressed: () async {
              final prefs = await SharedPreferences.getInstance();
              await prefs.setString('jale_url', urlCtrl.text.trim());
              await prefs.setString('jale_code', codeCtrl.text.trim());
              if (!mounted) return;
              setState(() {
                _serverUrl = urlCtrl.text.trim();
                _pairCode = codeCtrl.text.trim();
              });
              if (ctx.mounted) Navigator.pop(ctx);
              await _syncAll();
            },
            child: const Text('Kaydet ve Bağlan'),
          ),
        ],
      ),
    );
  }

  Widget _buildCommandTab() {
    final cpu = _telemetry['cpu'] ?? '--';
    final ram = _telemetry['ram'] ?? '--';
    final disk = _telemetry['disk'] ?? '--';

    return Column(
      children: [
        Container(
          margin: const EdgeInsets.all(10),
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
          decoration: BoxDecoration(
            color: const Color(0xFF0A1A2C),
            borderRadius: BorderRadius.circular(10),
            border: Border.all(
              color: _connected ? const Color(0xFF5DFFB0) : const Color(0xFFFF5D5D),
              width: 1,
            ),
          ),
          child: Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text('CPU: $cpu%  |  RAM: $ram%  |  DİSK: $disk%',
                  style: const TextStyle(fontSize: 12, color: Color(0xFFC8F1FF))),
              IconButton(
                icon: const Icon(Icons.mic, color: Color(0xFF3FB8FF)),
                tooltip: 'PC Mikrofonunu Dinle',
                onPressed: () => _sendAction('listen_now'),
              ),
            ],
          ),
        ),
        SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          padding: const EdgeInsets.symmetric(horizontal: 10),
          child: Row(
            children: [
              ActionChip(
                label: const Text('Aydınlat beni'),
                onPressed: () => _sendCommand('Aydınlat beni'),
              ),
              const SizedBox(width: 6),
              ActionChip(
                label: const Text('Sistemi analiz et'),
                onPressed: () => _sendCommand('Sistemi analiz et'),
              ),
              const SizedBox(width: 6),
              ActionChip(
                label: const Text('Nöbetçi eczane'),
                onPressed: () => _sendCommand('Bugün nöbetçi eczane hangisi?'),
              ),
              const SizedBox(width: 6),
              ActionChip(
                label: const Text('İptal'),
                onPressed: () => _sendAction('cancel'),
              ),
            ],
          ),
        ),
        const SizedBox(height: 6),
        Expanded(
          child: _logs.isEmpty
              ? const Center(child: Text('PC ile senkronize sohbet akışı burada görünür.'))
              : ListView.builder(
                  padding: const EdgeInsets.all(10),
                  itemCount: _logs.length,
                  itemBuilder: (ctx, i) {
                    final item = _logs[_logs.length - 1 - i] as Map<String, dynamic>;
                    final role = (item['role'] ?? 'SYSTEM').toString();
                    final text = (item['text'] ?? '').toString();
                    final color = role == 'USER'
                        ? const Color(0xFF5DFFB0)
                        : (role == 'JALE' ? const Color(0xFF3FB8FF) : const Color(0xFFFFB547));
                    return Container(
                      margin: const EdgeInsets.only(bottom: 8),
                      padding: const EdgeInsets.all(10),
                      decoration: BoxDecoration(
                        color: const Color(0xFF0A1A2C),
                        borderRadius: BorderRadius.circular(8),
                        border: Border(left: BorderSide(color: color, width: 3)),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(role, style: TextStyle(fontSize: 11, fontWeight: FontWeight.bold, color: color)),
                          const SizedBox(height: 4),
                          SelectableText(text, style: const TextStyle(fontSize: 13)),
                        ],
                      ),
                    );
                  },
                ),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(10, 4, 10, 10),
          child: Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _cmdCtrl,
                  onSubmitted: _sendCommand,
                  decoration: InputDecoration(
                    hintText: 'JALE\'ye komut yaz...',
                    filled: true,
                    fillColor: const Color(0xFF0A1A2C),
                    border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
                    contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              IconButton.filled(
                onPressed: () => _sendCommand(_cmdCtrl.text),
                icon: const Icon(Icons.send),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildPharmacyTab() {
    final items = (_pharmacyData?['items'] as List<dynamic>?) ?? [];
    final loc = (_pharmacyData?['location_label'] ?? 'Konum bekleniyor...').toString();
    final src = (_pharmacyData?['location_source'] ?? '').toString();
    final updated = (_pharmacyData?['updated_at'] ?? '--:--').toString();

    return Column(
      children: [
        ListTile(
          title: Text('➕ Nöbetçi Eczaneler ($loc)',
              style: const TextStyle(color: Color(0xFFFF5D5D), fontWeight: FontWeight.bold)),
          subtitle: Text('Kaynak: eczaneler.gen.tr • $src • $updated'),
          trailing: IconButton(
            icon: _pharmacyLoading
                ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2))
                : const Icon(Icons.refresh),
            onPressed: () => _loadPharmacies(true),
          ),
        ),
        Expanded(
          child: items.isEmpty
              ? const Center(child: Text('Eczane listesi yükleniyor veya PC bağlı değil.'))
              : ListView.builder(
                  padding: const EdgeInsets.symmetric(horizontal: 10),
                  itemCount: items.length,
                  itemBuilder: (ctx, i) {
                    final p = items[i] as Map<String, dynamic>;
                    final name = (p['name'] ?? '').toString();
                    final addr = (p['address'] ?? '').toString();
                    final phone = (p['phone'] ?? '').toString();
                    return Card(
                      child: ListTile(
                        title: Text(name, style: const TextStyle(fontWeight: FontWeight.bold)),
                        subtitle: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            if (addr.isNotEmpty) Text(addr),
                            if (phone.isNotEmpty)
                              Text('Tel: $phone', style: const TextStyle(color: Color(0xFF5DFFB0))),
                          ],
                        ),
                        trailing: IconButton(
                          icon: const Icon(Icons.copy, size: 18),
                          onPressed: () {
                            Clipboard.setData(ClipboardData(text: '$name - $addr $phone'));
                            _showSnack('Eczane bilgisi kopyalandı.');
                          },
                        ),
                      ),
                    );
                  },
                ),
        ),
      ],
    );
  }

  Widget _buildClipboardTab() {
    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.all(10),
          child: Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _clipCtrl,
                  decoration: InputDecoration(
                    hintText: 'PC panosuna metin veya link gönder...',
                    filled: true,
                    fillColor: const Color(0xFF0A1A2C),
                    border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              ElevatedButton(onPressed: _pushClipboard, child: const Text('Gönder')),
            ],
          ),
        ),
        Expanded(
          child: RefreshIndicator(
            onRefresh: _loadClipboard,
            child: _clipboardItems.isEmpty
                ? const Center(child: Text('Henüz paylaşılan pano kaydı yok.'))
                : ListView.builder(
                    padding: const EdgeInsets.symmetric(horizontal: 10),
                    itemCount: _clipboardItems.length,
                    itemBuilder: (ctx, i) {
                      final item = _clipboardItems[i] as Map<String, dynamic>;
                      final text = (item['text'] ?? '').toString();
                      final meta = '${item['source'] ?? ''} • ${item['time'] ?? ''}';
                      return Card(
                        child: ListTile(
                          title: SelectableText(text),
                          subtitle: Text(meta, style: const TextStyle(fontSize: 11)),
                          trailing: IconButton(
                            icon: const Icon(Icons.copy),
                            onPressed: () {
                              Clipboard.setData(ClipboardData(text: text));
                              _showSnack('Telefon panosuna kopyalandı.');
                            },
                          ),
                        ),
                      );
                    },
                  ),
          ),
        ),
      ],
    );
  }

  Widget _buildRadarNewsTab() {
    final layers = (_radarData?['layers'] as Map<String, dynamic>?) ?? {};
    final eqItems = (layers['deprem_tr']?['items'] as List<dynamic>?) ?? [];
    final eqText = eqItems.isNotEmpty
        ? '${eqItems[0]['buyukluk']} • ${eqItems[0]['yer']}'
        : 'Deprem verisi bekleniyor...';

    return Column(
      children: [
        Card(
          margin: const EdgeInsets.all(10),
          child: ListTile(
            leading: const Icon(Icons.radar, color: Color(0xFF3FB8FF)),
            title: const Text('Ultron Gözü · Canlı Radar'),
            subtitle: Text('Son Deprem (TR): $eqText'),
            trailing: IconButton(icon: const Icon(Icons.refresh), onPressed: _loadRadar),
          ),
        ),
        SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          padding: const EdgeInsets.symmetric(horizontal: 10),
          child: Row(
            children: ['gundem', 'ekonomi', 'teknoloji', 'spor'].map((cat) {
              return Padding(
                padding: const EdgeInsets.only(right: 6),
                child: ChoiceChip(
                  label: Text(cat.toUpperCase()),
                  selected: _newsCat == cat,
                  onSelected: (_) => _loadNews(cat),
                ),
              );
            }).toList(),
          ),
        ),
        Expanded(
          child: ListView.builder(
            padding: const EdgeInsets.all(10),
            itemCount: _newsItems.length,
            itemBuilder: (ctx, i) {
              final h = _newsItems[i] as Map<String, dynamic>;
              return Card(
                child: ListTile(
                  title: Text((h['baslik'] ?? '').toString(), style: const TextStyle(fontSize: 13)),
                  subtitle: Text((h['kaynak'] ?? '').toString(),
                      style: const TextStyle(fontSize: 11, color: Color(0xFF3FB8FF))),
                ),
              );
            },
          ),
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final pages = [
      _buildCommandTab(),
      _buildPharmacyTab(),
      _buildClipboardTab(),
      _buildRadarNewsTab(),
    ];

    return Scaffold(
      appBar: AppBar(
        title: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('JALE // MARK II', style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold)),
            Text(_statusText,
                style: TextStyle(
                  fontSize: 11,
                  color: _connected ? const Color(0xFF5DFFB0) : const Color(0xFFFFB547),
                )),
          ],
        ),
        actions: [
          IconButton(icon: const Icon(Icons.sync), tooltip: 'Tümünü Yenile', onPressed: _syncAll),
          IconButton(icon: const Icon(Icons.settings), tooltip: 'PC Eşleştirme', onPressed: _openSettingsDialog),
        ],
      ),
      body: pages[_tabIndex],
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tabIndex,
        onDestinationSelected: (i) => setState(() => _tabIndex = i),
        backgroundColor: const Color(0xFF06111D),
        destinations: const [
          NavigationDestination(icon: Icon(Icons.terminal), label: 'Komut'),
          NavigationDestination(icon: Icon(Icons.local_pharmacy), label: 'Eczane'),
          NavigationDestination(icon: Icon(Icons.content_paste), label: 'Pano'),
          NavigationDestination(icon: Icon(Icons.radar), label: 'Radar'),
        ],
      ),
    );
  }
}
