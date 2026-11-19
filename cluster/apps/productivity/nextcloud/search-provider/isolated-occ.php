<?php

// Run Nextcloud's console against the chosen backend in this process only.
use OCA\FullTextSearch\Service\PlatformService;
use OCP\Server;

chdir('/var/www/html');
require '/var/www/html/lib/base.php';

$platforms = [
    'opensearch' => 'OCA\\FullTextSearch_OpenSearch\\Platform\\OpenSearchPlatform',
    'elasticsearch' => 'OCA\\FullTextSearch_Elasticsearch\\Platform\\ElasticSearchPlatform',
];
$class = $platforms[getenv('SEARCH_BACKEND')] ?? throw new RuntimeException('Set SEARCH_BACKEND to opensearch or elasticsearch');
$service = Server::get(PlatformService::class);
$matches = array_filter($service->getPlatforms(), fn($wrapper) => $wrapper->getClass() === $class);
if (count($matches) !== 1) {
    throw new RuntimeException('Requested search platform was not uniquely discovered');
}
$wrapper = reset($matches);
$wrapper->getPlatform()->loadPlatform();
(new ReflectionProperty($service, 'platform'))->setValue($service, $wrapper);
if ($service->getPlatform()->getClass() !== $class) {
    throw new RuntimeException('Selected console search platform does not match the request');
}
require '/var/www/html/console.php';
