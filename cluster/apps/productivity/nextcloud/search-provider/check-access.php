<?php
declare(strict_types=1);

// Run inside the Nextcloud container. All writes target the dedicated probe index.
use OC\FullTextSearch\Model\DocumentAccess;
use OC\FullTextSearch\Model\IndexDocument;
use OCA\FullTextSearch\Model\Index;
use OCA\FullTextSearch\Model\SearchRequest;
use OCA\FullTextSearch\Model\SearchResult;
use OCA\FullTextSearch\Provider\TestProvider;
use OCA\FullTextSearch_OpenSearch\AppInfo\Application;
use OCA\FullTextSearch_OpenSearch\Platform\OpenSearchPlatform;
use OCA\FullTextSearch_OpenSearch\Service\ConfigService;
use OCA\FullTextSearch_OpenSearch\Service\IndexService;
use OCA\FullTextSearch_OpenSearch\Service\SearchService;
use OCP\AppFramework\Services\IAppConfig;
use OCP\FullTextSearch\Model\IIndex;
use OCP\FullTextSearch\Model\IIndexDocument;
use OCP\Server;
use Psr\Log\LoggerInterface;

require '/var/www/html/lib/base.php';
set_exception_handler(static function (Throwable $error): void {
    fwrite(STDERR, get_class($error) . ': ' . $error->getMessage() . PHP_EOL);
    exit(1);
});
$appConfig = (new Application())->getContainer()->get(IAppConfig::class);
$config = new class extends ConfigService {
    public function __construct() {}
    public function getOpenSearchIndex(): string { return 'nextcloud_provider_probe'; }
};
$logger = Server::get(LoggerInterface::class);
$platform = new OpenSearchPlatform($appConfig, $config, new IndexService($config, $appConfig, $logger), new SearchService($config, $logger), $logger);
$platform->loadPlatform();
$provider = Server::get(TestProvider::class);
if (!$platform->testPlatform()) {
    throw new RuntimeException('OpenSearch connection failed');
}
$platform->initializeIndex();
try {
    $platform->resetIndex($provider->getId());
    $write = function (string $owner, array $users, array $groups, bool $metadataOnly = false) use ($provider, $platform): void {
        $document = new IndexDocument($provider->getId(), $owner);
        $access = new DocumentAccess($owner);
        $access->setUsers($users);
        $access->setGroups($groups);
        $document->setAccess($access);
        if (!$metadataOnly) {
            $content = 'fixture attachment lookup';
            if ($owner === 'fixture-b') {
                // Exercise the local parser for a document beyond the binary ingest threshold.
                $content .= str_repeat(" fixture text.\n", 500000);
            }
            $document->setContent(base64_encode($content), IIndexDocument::ENCODED_BASE64);
        }
        $index = new Index($provider->getId(), $owner);
        $index->setStatus($metadataOnly ? IIndex::INDEX_OK : IIndex::INDEX_CONTENT);
        $document->setIndex($index);
        if ($platform->indexDocument($document)->getErrorCount() > 0) {
            throw new RuntimeException('Unable to index synthetic attachment: ' . json_encode($index->getErrors()));
        }
    };
    $search = function (string $viewer, array $groups, array $expected) use ($platform, $provider): void {
        $access = new DocumentAccess();
        $access->setViewerId($viewer);
        $access->setGroups($groups);
        $request = new SearchRequest();
        $request->setSearch('lookup');
        $result = new SearchResult($request);
        $result->setPlatform($platform);
        $result->setProvider($provider);
        $platform->searchRequest($result, $access);
        $actual = array_map(fn($doc) => $doc->getId(), $result->getDocuments());
        sort($actual);
        if ($actual !== $expected) {
            throw new RuntimeException('Unexpected visible fixture IDs for ' . $viewer . ': ' . json_encode($actual));
        }
    };
    $write('fixture-a', [], []);
    $write('fixture-b', [], []);
    sleep(3);
    $search('fixture-a', [], ['fixture-a']);
    $search('fixture-b', [], ['fixture-b']);
    $search('fixture-c', [], []);
    $write('fixture-b', ['fixture-a'], ['fixture-group'], true);
    sleep(3);
    $search('fixture-a', [], ['fixture-a', 'fixture-b']);
    $search('fixture-c', ['fixture-group'], ['fixture-b']);
    $write('fixture-b', [], [], true);
    sleep(3);
    $search('fixture-a', [], ['fixture-a']);
    $search('fixture-c', ['fixture-group'], []);
    echo "Passed attachment extraction, owner isolation, user sharing, group sharing and revocation.\n";
} finally {
    $platform->resetIndex('all');
}
